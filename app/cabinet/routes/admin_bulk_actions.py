"""Admin routes for bulk actions on users."""

import json
from datetime import UTC, datetime, timedelta

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy import delete as sa_delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.localization.texts import get_texts
from app.database.crud.subscription import (
    create_paid_subscription,
    extend_subscription,
    get_subscription_by_id,
    reactivate_subscription,
    reconcile_tariff_traffic_limit,
)
from app.database.crud.tariff import get_tariff_by_id
from app.database.crud.user import add_user_balance, get_user_by_id
from app.database.crud.user_promo_group import sync_user_primary_promo_group
from app.database.errors import is_missing_greenlet
from app.database.models import (
    PaymentMethod,
    PromoGroup,
    Subscription,
    SubscriptionServer,
    SubscriptionStatus,
    Tariff,
    TrafficPurchase,
    TransactionType,
    User,
    UserPromoGroup,
)
from app.services.traffic_purchase_service import add_subscription_traffic
from app.utils.subscription_time import local_days_until

from ..dependencies import get_cabinet_db, require_permission
from ..schemas.bulk_actions import (
    BulkActionParams,
    BulkActionType,
    BulkExecuteRequest,
    BulkExecuteResponse,
    BulkSubscriptionInfo,
    BulkUserResult,
)
from .admin_users import _sync_subscription_to_panel


logger = structlog.get_logger(__name__)

router = APIRouter(prefix='/admin/bulk', tags=['Cabinet Admin Bulk Actions'])


def _recurring_guard_message(error: ValueError) -> str:
    detail = str(error)
    if 'CisPay' in detail:
        key = 'ADMIN_BULK_AUTOPAY_CISPAY'
    elif 'HOT Pay' in detail:
        key = 'ADMIN_BULK_AUTOPAY_HOTPAY'
    else:
        logger.warning('Bulk action recurring guard failed', error=detail)
        key = 'ADMIN_BULK_AUTOPAY_ERROR'
    return get_texts('fa').t(key, '')


# ---------------------------------------------------------------------------
# Param validation helpers
# ---------------------------------------------------------------------------


def _require_days(params: BulkActionParams) -> int:
    if not params.days or params.days <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=get_texts('fa').t('ADMIN_BULK_DAYS_INVALID', ''),
        )
    return params.days


def _require_tariff_id(params: BulkActionParams) -> int:
    if params.tariff_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=get_texts('fa').t('ADMIN_BULK_TARIFF_REQUIRED', ''),
        )
    return params.tariff_id


def _require_traffic_gb(params: BulkActionParams) -> int:
    if not params.traffic_gb or params.traffic_gb <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=get_texts('fa').t('ADMIN_BULK_TRAFFIC_INVALID', ''),
        )
    return params.traffic_gb


def _require_amount_kopeks(params: BulkActionParams) -> int:
    if not params.amount_kopeks or params.amount_kopeks <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=get_texts('fa').t('ADMIN_BULK_AMOUNT_INVALID', ''),
        )
    return params.amount_kopeks


def _require_device_limit(params: BulkActionParams) -> int:
    if not params.device_limit or params.device_limit <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=get_texts('fa').t('ADMIN_BULK_DEVICES_INVALID', ''),
        )
    return params.device_limit


# ---------------------------------------------------------------------------
# Subscription resolver
# ---------------------------------------------------------------------------


def _known_subscriptions(user: User, fallback: Subscription | None = None) -> list[Subscription]:
    """Подписки пользователя, если они уже в сессии; иначе — только целевая.

    В режиме «по подписке» пользователь приходит из ``sub.user``, а его
    коллекция подписок в этот запрос не грузится. В async-сессии обращение
    к незагруженной коллекции не подтягивает её лениво, а роняет
    MissingGreenlet — на удалении подписки это падало прямо в ответ админу.
    """
    try:
        subs = getattr(user, 'subscriptions', None)
    except SQLAlchemyError as exc:
        if not is_missing_greenlet(exc):
            raise
        subs = None
    if subs is None:
        # Коллекция недоступна — отдаём хотя бы целевую подписку.
        return [fallback] if fallback is not None else []
    # Загруженный пустой список — это ответ «подписок нет», а не пробел
    # в данных: подставлять сюда целевую было бы враньём.
    return list(subs)


def _resolve_subscription(user: User, override: Subscription | None = None) -> Subscription | None:
    """Return the first active subscription or most recent one (multi/single tariff).

    If *override* is provided, return it directly (used when operating on a
    specific subscription_id rather than auto-resolving).
    """
    if override is not None:
        return override
    subs = getattr(user, 'subscriptions', None) or []
    return next((s for s in subs if s.is_active), subs[0] if subs else None)


# ---------------------------------------------------------------------------
# Per-user action handlers
# ---------------------------------------------------------------------------


async def _do_extend_subscription(
    db: AsyncSession,
    user: User,
    params: BulkActionParams,
    dry_run: bool,
    sub_override: Subscription | None = None,
) -> BulkUserResult:
    days = params.days  # already validated
    sub = _resolve_subscription(user, sub_override)
    if not sub:
        return BulkUserResult(user_id=user.id, success=False, message=get_texts('fa').t('ADMIN_BULK_NO_SUBSCRIPTION', ''), username=user.username)

    if dry_run:
        return BulkUserResult(
            user_id=user.id,
            success=True,
            message=get_texts('fa').t('ADMIN_BULK_EXTEND_PREVIEW', '').format(days=days),
            username=user.username,
        )

    await extend_subscription(db, sub, days)
    await db.refresh(sub)
    await _sync_subscription_to_panel(db, user, sub)

    return BulkUserResult(
        user_id=user.id,
        success=True,
        message=get_texts('fa').t('ADMIN_BULK_EXTEND_DONE', '').format(days=days),
        username=user.username,
    )


async def _do_cancel_subscription(
    db: AsyncSession,
    user: User,
    params: BulkActionParams,
    dry_run: bool,
    sub_override: Subscription | None = None,
) -> BulkUserResult:
    sub = _resolve_subscription(user, sub_override)
    if not sub:
        return BulkUserResult(user_id=user.id, success=False, message=get_texts('fa').t('ADMIN_BULK_NO_SUBSCRIPTION', ''), username=user.username)

    if dry_run:
        return BulkUserResult(
            user_id=user.id,
            success=True,
            message=get_texts('fa').t('ADMIN_BULK_CANCEL_PREVIEW', ''),
            username=user.username,
        )

    sub.status = SubscriptionStatus.EXPIRED.value
    sub.end_date = datetime.now(UTC)
    sub.grace_suppressed_until = sub.end_date
    # For daily tariffs: mark as paused to prevent auto-resume by DailySubscriptionService
    if sub.tariff and getattr(sub.tariff, 'is_daily', False):
        sub.is_daily_paused = True
    await db.commit()
    await db.refresh(sub)
    await _sync_subscription_to_panel(db, user, sub)

    return BulkUserResult(
        user_id=user.id,
        success=True,
        message=get_texts('fa').t('ADMIN_BULK_CANCEL_DONE', ''),
        username=user.username,
    )


async def _do_activate_subscription(
    db: AsyncSession,
    user: User,
    params: BulkActionParams,
    dry_run: bool,
    sub_override: Subscription | None = None,
) -> BulkUserResult:
    sub = _resolve_subscription(user, sub_override)
    if not sub:
        return BulkUserResult(user_id=user.id, success=False, message=get_texts('fa').t('ADMIN_BULK_NO_SUBSCRIPTION', ''), username=user.username)

    # Проверка дубликата в мультитарифном режиме
    if settings.is_multi_tariff_enabled() and sub.tariff_id:
        from app.database.crud.subscription import get_subscription_by_user_and_tariff

        existing = await get_subscription_by_user_and_tariff(db, user.id, sub.tariff_id)
        if existing and existing.id != sub.id:
            return BulkUserResult(
                user_id=user.id,
                success=False,
                message=get_texts('fa').t('ADMIN_BULK_ACTIVATE_DUPLICATE', ''),
                username=user.username,
            )

    if dry_run:
        return BulkUserResult(
            user_id=user.id,
            success=True,
            message=get_texts('fa').t('ADMIN_BULK_ACTIVATE_PREVIEW', ''),
            username=user.username,
        )

    from app.services.cispay_recurrent_guard import require_no_cispay

    try:
        await require_no_cispay(db, user_id=user.id, subscription_id=sub.id)
    except ValueError as error:
        result = BulkUserResult(user_id=user.id, success=False, message=_recurring_guard_message(error), username=user.username)
        await db.rollback()
        return result

    # Оверлей грейса, осевший в подписке (v4.10–4.11), — не её срок: вернуть до расчёта.
    from app.services.grace_access_echo import undo_grace_overlay_echo
    from app.services.traffic_accounting_service import stage_authorized_activation

    sub = await stage_authorized_activation(db, sub)
    await undo_grace_overlay_echo(db, sub)
    sub.status = SubscriptionStatus.ACTIVE.value
    if sub.end_date and sub.end_date <= datetime.now(UTC):
        # Extend by 30 days if expired
        sub.end_date = datetime.now(UTC) + timedelta(days=30)
        sub.pending_panel_expire_at = sub.end_date
    # Условия тарифа на новый срок: база тарифа + активные докупки.
    await reconcile_tariff_traffic_limit(db, sub)
    await db.commit()
    await db.refresh(sub)
    await _sync_subscription_to_panel(db, user, sub)

    return BulkUserResult(
        user_id=user.id,
        success=True,
        message=get_texts('fa').t('ADMIN_BULK_ACTIVATE_DONE', ''),
        username=user.username,
    )


async def _do_change_tariff(
    db: AsyncSession,
    user: User,
    params: BulkActionParams,
    tariff: Tariff,
    dry_run: bool,
    sub_override: Subscription | None = None,
) -> BulkUserResult:
    sub = _resolve_subscription(user, sub_override)
    if not sub:
        return BulkUserResult(user_id=user.id, success=False, message=get_texts('fa').t('ADMIN_BULK_NO_SUBSCRIPTION', ''), username=user.username)

    # Проверка дубликата в мультитарифном режиме
    if settings.is_multi_tariff_enabled() and tariff.id != sub.tariff_id:
        from app.database.crud.subscription import get_subscription_by_user_and_tariff

        existing = await get_subscription_by_user_and_tariff(db, user.id, tariff.id)
        if existing and existing.id != sub.id:
            return BulkUserResult(
                user_id=user.id,
                success=False,
                message=get_texts('fa').t('ADMIN_BULK_TARIFF_DUPLICATE', ''),
                username=user.username,
            )

    if dry_run:
        return BulkUserResult(
            user_id=user.id,
            success=True,
            message=get_texts('fa').t('ADMIN_BULK_TARIFF_PREVIEW', '').format(name=tariff.name),
            username=user.username,
        )

    from app.services.cispay_recurrent_guard import require_no_cispay

    try:
        await require_no_cispay(db, user_id=user.id, subscription_id=sub.id)
    except ValueError as error:
        result = BulkUserResult(user_id=user.id, success=False, message=_recurring_guard_message(error), username=user.username)
        await db.rollback()
        return result

    # Preserve extra purchased devices above the old tariff's base limit
    from app.database.crud.subscription import calc_device_limit_on_admin_tariff_change
    from app.services.paid_traffic_reset_service import prepare_admin_tariff_accounting
    from app.services.traffic_accounting_service import change_managed_tariff_locked

    sub, managed_panel = await prepare_admin_tariff_accounting(db, sub)
    if managed_panel is not None and sub.tariff_id == tariff.id:
        return BulkUserResult(user_id=user.id, success=True, message=get_texts('fa').t('ADMIN_BULK_TARIFF_SAME', ''), username=user.username)

    old_tariff = await get_tariff_by_id(db, sub.tariff_id) if sub.tariff_id else None

    if sub.tariff_id != tariff.id:
        sub.daily_devices_billing_version = 0
    sub.tariff_id = tariff.id
    if managed_panel is not None:
        sub.tariff = tariff
    sub.traffic_limit_gb = tariff.traffic_limit_gb
    sub.device_limit = calc_device_limit_on_admin_tariff_change(
        current_device_limit=sub.device_limit,
        old_tariff_device_limit=old_tariff.device_limit if old_tariff else None,
        new_tariff_device_limit=tariff.device_limit,
        max_device_limit=tariff.max_device_limit,
    )
    # Set squads from tariff
    sub.connected_squads = tariff.allowed_squads or []

    # NB: changing the tariff is a *relabel*, not a purchase — we deliberately
    # do NOT flip is_trial here. Bug #629889: flipping a 1-day trial to
    # is_trial=False left a phantom "paid" subscription that, once its trial
    # day expired, got picked up by try_auto_extend_expired_after_topup (which
    # only renews is_trial=False subs) and granted a full ~30-day tariff period.
    # A trial stays a trial across a tariff change and expires normally.

    # Reset purchased traffic on tariff change
    await db.execute(sa_delete(TrafficPurchase).where(TrafficPurchase.subscription_id == sub.id))
    sub.purchased_traffic_gb = 0
    sub.traffic_reset_at = None

    if settings.RESET_TRAFFIC_ON_TARIFF_SWITCH and managed_panel is None:
        sub.traffic_used_gb = 0.0

    # Record tariff change transaction
    from app.database.crud.transaction import create_transaction

    change_transaction = await create_transaction(
        db=db,
        user_id=user.id,
        type=TransactionType.SUBSCRIPTION_PAYMENT,
        amount_kopeks=0,
        description=f"Смена тарифа (массовое действие) на '{tariff.name}'",
        commit=False,
    )

    if managed_panel is not None:
        await change_managed_tariff_locked(
            db,
            sub,
            managed_panel,
            operation_key=f'admin-switch:{change_transaction.id}',
            reset_base=settings.RESET_TRAFFIC_ON_TARIFF_SWITCH,
        )

    await db.commit()
    await db.refresh(sub)

    # Sync to RemnaWave panel
    try:
        await _sync_subscription_to_panel(
            db,
            user,
            sub,
            reset_traffic=settings.RESET_TRAFFIC_ON_TARIFF_SWITCH and managed_panel is None,
            reset_traffic_reason='смена тарифа (bulk action)',
        )
    except Exception as e:
        logger.error('Failed to sync tariff switch with RemnaWave', user_id=user.id, error=e)

    return BulkUserResult(
        user_id=user.id,
        success=True,
        message=get_texts('fa').t('ADMIN_BULK_TARIFF_DONE', '').format(name=tariff.name),
        username=user.username,
    )


async def _do_add_traffic(
    db: AsyncSession,
    user: User,
    params: BulkActionParams,
    dry_run: bool,
    sub_override: Subscription | None = None,
) -> BulkUserResult:
    traffic_gb = params.traffic_gb  # already validated
    sub = _resolve_subscription(user, sub_override)
    if not sub:
        return BulkUserResult(user_id=user.id, success=False, message=get_texts('fa').t('ADMIN_BULK_NO_SUBSCRIPTION', ''), username=user.username)

    if dry_run:
        return BulkUserResult(
            user_id=user.id,
            success=True,
            message=get_texts('fa').t('ADMIN_BULK_TRAFFIC_PREVIEW', '').format(traffic=traffic_gb),
            username=user.username,
        )

    from app.services.traffic_purchase_service import prepare_traffic_purchase

    accounting_panel = None
    if sub.traffic_limit_gb:
        sub, accounting_panel = await prepare_traffic_purchase(db, sub)
    await add_subscription_traffic(db, sub, traffic_gb, panel=accounting_panel)
    # Reactivate subscription if it was LIMITED/EXPIRED
    await reactivate_subscription(db, sub)
    await db.refresh(sub)

    await _sync_subscription_to_panel(db, user, sub)

    # Explicitly enable user on panel (PATCH may not clear LIMITED status)
    _enable_panel_user_id = (
        sub.remnawave_id if settings.is_multi_tariff_enabled() else getattr(user, 'remnawave_id', None)
    )
    if _enable_panel_user_id and sub.status == 'active':
        try:
            from app.services.subscription_service import SubscriptionService

            subscription_service = SubscriptionService()
            await subscription_service.enable_remnawave_user(_enable_panel_user_id)
        except Exception:
            pass  # "User already enabled" is expected for active subscriptions

    return BulkUserResult(
        user_id=user.id,
        success=True,
        message=get_texts('fa').t('ADMIN_BULK_TRAFFIC_DONE', '').format(traffic=traffic_gb),
        username=user.username,
    )


async def _do_add_balance(
    db: AsyncSession,
    user: User,
    params: BulkActionParams,
    dry_run: bool,
) -> BulkUserResult:
    amount_kopeks = params.amount_kopeks  # already validated

    if dry_run:
        return BulkUserResult(
            user_id=user.id,
            success=True,
            message=get_texts('fa').t('ADMIN_BULK_BALANCE_PREVIEW', '').format(amount=settings.format_price(amount_kopeks, round_kopeks=False)),
            username=user.username,
        )

    success = await add_user_balance(
        db=db,
        user=user,
        amount_kopeks=amount_kopeks,
        description=params.balance_description,
        create_transaction=True,
        transaction_type=TransactionType.DEPOSIT,
        payment_method=PaymentMethod.MANUAL,
    )
    if not success:
        return BulkUserResult(
            user_id=user.id,
            success=False,
            message=get_texts('fa').t('ADMIN_BULK_BALANCE_FAILED', ''),
            username=user.username,
        )

    return BulkUserResult(
        user_id=user.id,
        success=True,
        message=get_texts('fa').t('ADMIN_BULK_BALANCE_DONE', '').format(amount=settings.format_price(amount_kopeks, round_kopeks=False)),
        username=user.username,
    )


async def _do_assign_promo_group(
    db: AsyncSession,
    user: User,
    params: BulkActionParams,
    dry_run: bool,
) -> BulkUserResult:
    promo_group_id = params.promo_group_id  # may be None (= remove)

    if dry_run:
        action_msg = get_texts('fa').t('ADMIN_BULK_PROMO_PREVIEW', '').format(group=promo_group_id) if promo_group_id else get_texts('fa').t('ADMIN_BULK_PROMO_REMOVE_PREVIEW', '')
        return BulkUserResult(user_id=user.id, success=True, message=action_msg, username=user.username)

    # Delete existing M2M entries
    await db.execute(sa_delete(UserPromoGroup).where(UserPromoGroup.user_id == user.id))

    if promo_group_id is not None:
        db.add(
            UserPromoGroup(
                user_id=user.id,
                promo_group_id=promo_group_id,
                assigned_by='admin',
            )
        )

    await db.flush()
    await sync_user_primary_promo_group(db, user.id)
    await db.commit()
    await db.refresh(user)

    action_msg = get_texts('fa').t('ADMIN_BULK_PROMO_DONE', '').format(group=promo_group_id) if promo_group_id else get_texts('fa').t('ADMIN_BULK_PROMO_REMOVED', '')
    return BulkUserResult(user_id=user.id, success=True, message=action_msg, username=user.username)


async def _do_set_devices(
    db: AsyncSession,
    user: User,
    params: BulkActionParams,
    dry_run: bool,
    sub_override: Subscription | None = None,
) -> BulkUserResult:
    device_limit = params.device_limit  # already validated
    sub = _resolve_subscription(user, sub_override)
    if not sub:
        return BulkUserResult(user_id=user.id, success=False, message=get_texts('fa').t('ADMIN_BULK_NO_SUBSCRIPTION', ''), username=user.username)

    if dry_run:
        return BulkUserResult(
            user_id=user.id,
            success=True,
            message=get_texts('fa').t('ADMIN_BULK_DEVICES_PREVIEW', '').format(count=device_limit),
            username=user.username,
        )

    from app.services.cispay_recurrent_guard import require_no_cispay

    try:
        await require_no_cispay(db, user_id=user.id, subscription_id=sub.id)
    except ValueError as error:
        result = BulkUserResult(user_id=user.id, success=False, message=_recurring_guard_message(error), username=user.username)
        await db.rollback()
        return result

    sub.device_limit = device_limit
    await db.commit()
    await db.refresh(sub)
    await _sync_subscription_to_panel(db, user, sub)

    return BulkUserResult(
        user_id=user.id,
        success=True,
        message=get_texts('fa').t('ADMIN_BULK_DEVICES_DONE', '').format(count=device_limit),
        username=user.username,
    )


async def _do_delete_subscription(
    db: AsyncSession,
    user: User,
    params: BulkActionParams,
    dry_run: bool,
    sub_override: Subscription | None = None,
) -> BulkUserResult:
    sub = _resolve_subscription(user, sub_override)
    if not sub:
        return BulkUserResult(user_id=user.id, success=False, message=get_texts('fa').t('ADMIN_BULK_NO_SUBSCRIPTION', ''), username=user.username)

    tariff_name = sub.tariff.name if sub.tariff else f'#{sub.id}'

    # Protect active paid subscriptions from accidental deletion
    if sub.is_active and not sub.is_trial and not params.force_delete_active_paid:
        return BulkUserResult(
            user_id=user.id,
            success=False,
            message=get_texts('fa').t('ADMIN_BULK_PAID_DELETE_BLOCKED', '').format(name=tariff_name),
            username=user.username,
            subscriptions=_build_subscription_info(_known_subscriptions(user, sub)),
        )

    if dry_run:
        return BulkUserResult(
            user_id=user.id,
            success=True,
            message=get_texts('fa').t('ADMIN_BULK_DELETE_SUB_PREVIEW', '').format(name=tariff_name),
            username=user.username,
        )

    from app.services.grace_access_runtime import (
        GraceAccessDeletionBlocked,
        ensure_no_open_grace_for_subscriptions,
    )

    blocked_user_id = user.id
    blocked_username = user.username
    blocked_subscriptions = _build_subscription_info(_known_subscriptions(user, sub))
    try:
        await ensure_no_open_grace_for_subscriptions(db, (sub.id,))
    except GraceAccessDeletionBlocked:
        return BulkUserResult(
            user_id=blocked_user_id,
            success=False,
            message=get_texts('fa').t('ADMIN_BULK_GRACE_DELETE_BLOCKED', '').format(name=tariff_name),
            username=blocked_username,
            subscriptions=blocked_subscriptions,
        )

    # Best-effort: stop Platega SBP autopay before the row disappears — the
    # platega_subscriptions record CASCADE-deletes with it, so cancelling
    # after the delete would find nothing to cancel on Platega's side.
    # NOTE: this commits its own transaction internally, which releases the
    # grace-guard's Postgres advisory lock acquired just above. It therefore
    # runs BEFORE any irreversible panel/DB step, and the guard is
    # re-acquired immediately below — closing that window before anything
    # that can't be undone happens.
    from app.services.cashera_recurring_cancel import cancel_cashera_recurring_for_subscription_safe
    from app.services.payment.lava import cancel_lava_recurring_for_subscription_safe
    from app.services.payment.platega import cancel_platega_recurring_for_subscription_safe

    await cancel_platega_recurring_for_subscription_safe(db, sub.id)

    await cancel_lava_recurring_for_subscription_safe(db, sub.id)
    await cancel_cashera_recurring_for_subscription_safe(db, sub.id)
    try:
        await ensure_no_open_grace_for_subscriptions(db, (sub.id,))
    except GraceAccessDeletionBlocked:
        return BulkUserResult(
            user_id=blocked_user_id,
            success=False,
            message=get_texts('fa').t('ADMIN_BULK_GRACE_DELETE_BLOCKED', '').format(name=tariff_name),
            username=blocked_username,
            subscriptions=blocked_subscriptions,
        )

    # Deactivate in RemnaWave panel first
    _sub_panel_user_id = sub.remnawave_id if settings.is_multi_tariff_enabled() else getattr(user, 'remnawave_id', None)
    if _sub_panel_user_id:
        try:
            from app.services.subscription_service import SubscriptionService

            subscription_service = SubscriptionService()
            await subscription_service.disable_remnawave_user(_sub_panel_user_id, db=db)
        except Exception as e:
            logger.warning('Failed to disable user in RemnaWave during subscription delete', error=e)

    # Delete related records then subscription
    await db.execute(sa_delete(SubscriptionServer).where(SubscriptionServer.subscription_id == sub.id))
    await db.execute(sa_delete(TrafficPurchase).where(TrafficPurchase.subscription_id == sub.id))
    await db.execute(sa_delete(Subscription).where(Subscription.id == sub.id))
    await db.commit()

    return BulkUserResult(
        user_id=user.id,
        success=True,
        message=get_texts('fa').t('ADMIN_BULK_DELETE_SUB_DONE', '').format(name=tariff_name),
        username=user.username,
        subscriptions=[],
    )


async def _do_delete_user(
    db: AsyncSession,
    user: User,
    params: BulkActionParams,
    dry_run: bool,
    sub_override: Subscription | None = None,
    *,
    admin_id: int = 0,
) -> BulkUserResult:
    username = user.username
    user_id = user.id

    if dry_run:
        return BulkUserResult(
            user_id=user_id,
            success=True,
            message=get_texts('fa').t('ADMIN_BULK_DELETE_USER_PREVIEW', ''),
            username=username,
            subscriptions=[],
        )

    try:
        from app.services.user_service import UserService

        user_service = UserService()
        result = await user_service.delete_user_account(
            db,
            user_id,
            admin_id=admin_id,
            force_panel_delete=params.delete_from_panel,
        )

        if result.bot_deleted:
            panel_note = ''
            if params.delete_from_panel:
                panel_note = get_texts('fa').t('ADMIN_BULK_PANEL_DELETED', '') if result.panel_deleted else get_texts('fa').t('ADMIN_BULK_PANEL_FAILED', '')
            return BulkUserResult(
                user_id=user_id,
                success=True,
                message=get_texts('fa').t('ADMIN_BULK_DELETE_USER_DONE', '').format(note=panel_note),
                username=username,
                subscriptions=[],
            )
        return BulkUserResult(
            user_id=user_id,
            success=False,
            message=get_texts('fa').t('ADMIN_BULK_DELETE_FAILED', ''),
            username=username,
            subscriptions=[],
        )
    except Exception as e:
        logger.exception('Failed to delete user in bulk action', user_id=user_id, error=str(e))
        return BulkUserResult(
            user_id=user_id,
            success=False,
            message=get_texts('fa').t('ADMIN_BULK_DELETE_INTERNAL', ''),
            username=username,
            subscriptions=[],
        )


async def _do_grant_subscription(
    db: AsyncSession,
    user: User,
    params: BulkActionParams,
    tariff: Tariff,
    dry_run: bool,
) -> BulkUserResult:
    days = params.days  # already validated
    is_multi_tariff = settings.is_multi_tariff_enabled()
    subs = getattr(user, 'subscriptions', None) or []

    # Check for existing active subscription
    if is_multi_tariff:
        from app.database.crud.subscription import get_subscription_by_user_and_tariff

        existing = await get_subscription_by_user_and_tariff(db, user.id, tariff.id)
        if existing:
            return BulkUserResult(
                user_id=user.id,
                success=False,
                message=get_texts('fa').t('ADMIN_BULK_GRANT_DUPLICATE', ''),
                username=user.username,
                subscriptions=_build_subscription_info(subs),
            )
    else:
        active_sub = next((s for s in subs if s.is_active), None)
        if active_sub:
            return BulkUserResult(
                user_id=user.id,
                success=False,
                message=get_texts('fa').t('ADMIN_BULK_GRANT_ACTIVE', ''),
                username=user.username,
                subscriptions=_build_subscription_info(subs),
            )

    if dry_run:
        return BulkUserResult(
            user_id=user.id,
            success=True,
            message=get_texts('fa').t('ADMIN_BULK_GRANT_PREVIEW', '').format(name=tariff.name, days=days),
            username=user.username,
            subscriptions=_build_subscription_info(subs),
        )

    connected_squads = tariff.allowed_squads or []

    from sqlalchemy.exc import IntegrityError

    try:
        new_sub = await create_paid_subscription(
            db=db,
            user_id=user.id,
            duration_days=days,
            traffic_limit_gb=tariff.traffic_limit_gb,
            device_limit=tariff.device_limit,
            is_trial=False,
            tariff_id=tariff.id,
            connected_squads=connected_squads,
        )
    except IntegrityError:
        await db.rollback()
        return BulkUserResult(
            user_id=user.id,
            success=False,
            message=get_texts('fa').t('ADMIN_BULK_GRANT_DUPLICATE', ''),
            username=user.username,
            subscriptions=_build_subscription_info(subs),
        )

    # Sync to RemnaWave panel
    try:
        await _sync_subscription_to_panel(db, user, new_sub)
    except Exception as e:
        logger.error('Failed to sync new subscription with RemnaWave', user_id=user.id, error=e)

    # Refresh user to get updated subscriptions list
    await db.refresh(user, ['subscriptions'])
    refreshed_subs = getattr(user, 'subscriptions', None) or []

    return BulkUserResult(
        user_id=user.id,
        success=True,
        message=get_texts('fa').t('ADMIN_BULK_GRANT_DONE', '').format(name=tariff.name, days=days),
        username=user.username,
        subscriptions=_build_subscription_info(refreshed_subs),
    )


# ---------------------------------------------------------------------------
# Subscription info helper
# ---------------------------------------------------------------------------


def _build_subscription_info(subs: list[Subscription]) -> list[BulkSubscriptionInfo]:
    """Build a compact list of subscription info for the frontend."""
    result = []
    for sub in subs:
        days_remaining = 0
        if sub.end_date:
            days_remaining = local_days_until(sub.end_date)

        tariff_name = None
        if sub.tariff:
            tariff_name = sub.tariff.name

        result.append(
            BulkSubscriptionInfo(
                id=sub.id,
                tariff_id=sub.tariff_id,
                tariff_name=tariff_name,
                status=sub.status,
                days_remaining=days_remaining,
                traffic_used_gb=sub.traffic_used_gb or 0,
                traffic_limit_gb=sub.traffic_limit_gb or 0,
                device_limit=sub.device_limit or 0,
            )
        )
    return result


# ---------------------------------------------------------------------------
# Action dispatcher
# ---------------------------------------------------------------------------

_ACTION_HANDLERS = {
    BulkActionType.EXTEND_SUBSCRIPTION: _do_extend_subscription,
    BulkActionType.ADD_DAYS: _do_extend_subscription,
    BulkActionType.CANCEL_SUBSCRIPTION: _do_cancel_subscription,
    BulkActionType.ACTIVATE_SUBSCRIPTION: _do_activate_subscription,
    BulkActionType.ADD_TRAFFIC: _do_add_traffic,
    BulkActionType.ADD_BALANCE: _do_add_balance,
    BulkActionType.ASSIGN_PROMO_GROUP: _do_assign_promo_group,
    BulkActionType.SET_DEVICES: _do_set_devices,
    BulkActionType.DELETE_SUBSCRIPTION: _do_delete_subscription,
    BulkActionType.DELETE_USER: _do_delete_user,
}


# ---------------------------------------------------------------------------
# Pre-loop validation & tariff loading (shared by streaming / non-streaming)
# ---------------------------------------------------------------------------


async def _validate_and_prepare(
    db: AsyncSession,
    action: BulkActionType,
    params: BulkActionParams,
) -> Tariff | None:
    """Validate required params and pre-load tariff.  Returns the tariff or None."""
    if action in (BulkActionType.EXTEND_SUBSCRIPTION, BulkActionType.ADD_DAYS):
        _require_days(params)
    elif action == BulkActionType.CHANGE_TARIFF:
        _require_tariff_id(params)
    elif action == BulkActionType.ADD_TRAFFIC:
        _require_traffic_gb(params)
    elif action == BulkActionType.ADD_BALANCE:
        _require_amount_kopeks(params)
    elif action == BulkActionType.SET_DEVICES:
        _require_device_limit(params)
    elif action == BulkActionType.GRANT_SUBSCRIPTION:
        _require_tariff_id(params)
        _require_days(params)

    tariff: Tariff | None = None
    if action in (BulkActionType.CHANGE_TARIFF, BulkActionType.GRANT_SUBSCRIPTION):
        tariff = await get_tariff_by_id(db, params.tariff_id)
        if not tariff:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=get_texts('fa').t('ADMIN_BULK_TARIFF_NOT_FOUND', ''),
            )

    if action == BulkActionType.ASSIGN_PROMO_GROUP and params.promo_group_id is not None:
        result = await db.execute(select(PromoGroup).where(PromoGroup.id == params.promo_group_id))
        if not result.scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=get_texts('fa').t('ADMIN_BULK_PROMO_NOT_FOUND', ''),
            )

    return tariff


async def _execute_for_user(
    db: AsyncSession,
    uid: int,
    action: BulkActionType,
    params: BulkActionParams,
    tariff: Tariff | None,
    dry_run: bool,
    admin_id: int = 0,
) -> BulkUserResult:
    """Execute the bulk action for a single user.  Handles exceptions internally."""
    try:
        user = await get_user_by_id(db, uid)
        if not user:
            return BulkUserResult(user_id=uid, success=False, message=get_texts('fa').t('ADMIN_BULK_USER_NOT_FOUND', ''))

        if action == BulkActionType.CHANGE_TARIFF:
            result = await _do_change_tariff(db, user, params, tariff, dry_run)
        elif action == BulkActionType.GRANT_SUBSCRIPTION:
            result = await _do_grant_subscription(db, user, params, tariff, dry_run)
        elif action == BulkActionType.DELETE_USER:
            result = await _do_delete_user(db, user, params, dry_run, admin_id=admin_id)
        elif action in _ACTION_HANDLERS:
            handler = _ACTION_HANDLERS[action]
            result = await handler(db, user, params, dry_run)
        else:
            result = BulkUserResult(user_id=uid, success=False, message=get_texts('fa').t('ADMIN_BULK_UNKNOWN_ACTION', '').format(action=action))

        # Attach subscription info to result when not already set
        if result.subscriptions is None:
            result.subscriptions = _build_subscription_info(_known_subscriptions(user))

        return result

    except Exception as exc:
        logger.error('Bulk action failed for user', user_id=uid, action=action, error=str(exc))
        try:
            await db.rollback()
        except Exception:
            pass
        return BulkUserResult(user_id=uid, success=False, message=get_texts('fa').t('ADMIN_BULK_ACTION_FAILED', ''))


# Actions that operate on the user, not on a specific subscription
_USER_LEVEL_ACTIONS: set[BulkActionType] = {
    BulkActionType.ADD_BALANCE,
    BulkActionType.ASSIGN_PROMO_GROUP,
    BulkActionType.GRANT_SUBSCRIPTION,
    BulkActionType.DELETE_USER,
}


async def _execute_for_subscription(
    db: AsyncSession,
    sub_id: int,
    action: BulkActionType,
    params: BulkActionParams,
    tariff: Tariff | None,
    dry_run: bool,
) -> BulkUserResult:
    """Execute the bulk action for a single subscription.  Handles exceptions internally."""
    try:
        sub = await get_subscription_by_id(db, sub_id)
        if not sub:
            return BulkUserResult(user_id=0, subscription_id=sub_id, success=False, message=get_texts('fa').t('ADMIN_BULK_SUBSCRIPTION_NOT_FOUND', ''))

        user = sub.user
        if not user:
            return BulkUserResult(
                user_id=0, subscription_id=sub_id, success=False, message=get_texts('fa').t('ADMIN_BULK_SUBSCRIPTION_USER_MISSING', '')
            )

        if action == BulkActionType.CHANGE_TARIFF:
            result = await _do_change_tariff(db, user, params, tariff, dry_run, sub_override=sub)
        elif action in _ACTION_HANDLERS:
            handler = _ACTION_HANDLERS[action]
            result = await handler(db, user, params, dry_run, sub_override=sub)
        else:
            result = BulkUserResult(
                user_id=user.id, subscription_id=sub_id, success=False, message=get_texts('fa').t('ADMIN_BULK_UNKNOWN_ACTION', '').format(action=action)
            )

        result.subscription_id = sub_id

        # Attach subscription info — use the targeted sub directly to avoid
        # MissingGreenlet from lazy-loading user.subscriptions in async mode
        if result.subscriptions is None:
            result.subscriptions = _build_subscription_info([sub])

        return result

    except Exception as exc:
        logger.error('Bulk action failed for subscription', subscription_id=sub_id, action=action, error=str(exc))
        try:
            await db.rollback()
        except Exception:
            pass
        return BulkUserResult(user_id=0, subscription_id=sub_id, success=False, message=get_texts('fa').t('ADMIN_BULK_ACTION_FAILED', ''))


# ---------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------


@router.post('/execute')
async def bulk_execute(
    request: BulkExecuteRequest,
    stream: bool = Query(default=False, description='Stream progress via SSE'),
    admin: User = Depends(require_permission('bulk_actions:execute')),
    db: AsyncSession = Depends(get_cabinet_db),
):
    """Execute a bulk action on multiple users or subscriptions.

    When ``stream=true``, returns a ``text/event-stream`` response with
    per-user progress events followed by a final summary event.
    Otherwise returns a single JSON response (default, backwards-compatible).
    """
    action = request.action
    params = request.params
    dry_run = request.dry_run

    # Идентичность админа снимаем ДО работы: любой откат внутри цикла
    # (ensure_no_open_grace_for_subscriptions, обработчик ошибок _execute_for_*)
    # экспайрит все объекты сессии, включая самого админа, и следующее чтение
    # admin.id уронило бы MissingGreenlet весь запрос — вместе с уже
    # закоммиченными результатами. Та же дисциплина, что в _do_delete_subscription.
    admin_id = admin.id

    # Delete user requires elevated permission
    if action == BulkActionType.DELETE_USER:
        from app.services.permission_service import PermissionService

        allowed, _ = await PermissionService.check_permission(db, admin, 'users:delete')
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=get_texts('fa').t('ADMIN_BULK_DELETE_PERMISSION', ''),
            )

    # Determine target mode: subscription_ids or user_ids
    use_subscription_ids = request.subscription_ids is not None

    if use_subscription_ids and action in _USER_LEVEL_ACTIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=get_texts('fa').t('ADMIN_BULK_USER_LEVEL_ONLY', '').format(action=action),
        )

    tariff = await _validate_and_prepare(db, action, params)

    if use_subscription_ids:
        sub_ids = list(dict.fromkeys(request.subscription_ids))

        if stream:
            return StreamingResponse(
                _stream_bulk_execute_subscriptions(db, sub_ids, action, params, tariff, dry_run, admin_id),
                media_type='text/event-stream',
            )

        # --- Non-streaming subscription path ---
        results: list[BulkUserResult] = []
        success_count = 0
        error_count = 0
        skipped_count = 0

        for sid in sub_ids:
            result = await _execute_for_subscription(db, sid, action, params, tariff, dry_run)

            results.append(result)
            if result.message in (get_texts('fa').t('ADMIN_BULK_SUBSCRIPTION_NOT_FOUND', ''), get_texts('fa').t('ADMIN_BULK_SUBSCRIPTION_USER_MISSING', '')):
                skipped_count += 1
            elif result.success:
                success_count += 1
            else:
                error_count += 1

        logger.info(
            'Bulk action completed (subscription mode)',
            admin_id=admin_id,
            action=action,
            total=len(sub_ids),
            success_count=success_count,
            error_count=error_count,
            skipped_count=skipped_count,
            dry_run=dry_run,
        )

        return BulkExecuteResponse(
            action=action,
            total=len(sub_ids),
            success_count=success_count,
            error_count=error_count,
            skipped_count=skipped_count,
            dry_run=dry_run,
            results=results,
        )

    # --- user_ids mode (original) ---
    user_ids = list(dict.fromkeys(request.user_ids))

    if stream:
        return StreamingResponse(
            _stream_bulk_execute(db, user_ids, action, params, tariff, dry_run, admin_id),
            media_type='text/event-stream',
        )

    results = []
    success_count = 0
    error_count = 0
    skipped_count = 0

    for uid in user_ids:
        result = await _execute_for_user(db, uid, action, params, tariff, dry_run, admin_id=admin_id)

        results.append(result)
        if result.message == get_texts('fa').t('ADMIN_BULK_USER_NOT_FOUND', ''):
            skipped_count += 1
        elif result.success:
            success_count += 1
        else:
            error_count += 1

    logger.info(
        'Bulk action completed',
        admin_id=admin_id,
        action=action,
        total=len(user_ids),
        success_count=success_count,
        error_count=error_count,
        skipped_count=skipped_count,
        dry_run=dry_run,
    )

    return BulkExecuteResponse(
        action=action,
        total=len(user_ids),
        success_count=success_count,
        error_count=error_count,
        skipped_count=skipped_count,
        dry_run=dry_run,
        results=results,
    )


# ---------------------------------------------------------------------------
# SSE streaming generator
# ---------------------------------------------------------------------------


async def _stream_bulk_execute(
    db: AsyncSession,
    user_ids: list[int],
    action: BulkActionType,
    params: BulkActionParams,
    tariff: Tariff | None,
    dry_run: bool,
    admin_id: int,
):
    """Yield SSE events for each processed user, then a final summary."""
    total = len(user_ids)
    success_count = 0
    error_count = 0
    skipped_count = 0

    for i, uid in enumerate(user_ids):
        result = await _execute_for_user(db, uid, action, params, tariff, dry_run, admin_id=admin_id)

        if result.message == get_texts('fa').t('ADMIN_BULK_USER_NOT_FOUND', ''):
            skipped_count += 1
        elif result.success:
            success_count += 1
        else:
            error_count += 1

        progress = {
            'type': 'progress',
            'current': i + 1,
            'total': total,
            'user_id': uid,
            'subscription_id': result.subscription_id,
            'success': result.success,
            'message': result.message,
            'username': result.username,
            'subscriptions': [s.model_dump() for s in result.subscriptions] if result.subscriptions else None,
        }
        yield f'data: {json.dumps(progress, ensure_ascii=False)}\n\n'

    logger.info(
        'Bulk action completed (streamed)',
        admin_id=admin_id,
        action=action,
        total=total,
        success_count=success_count,
        error_count=error_count,
        skipped_count=skipped_count,
        dry_run=dry_run,
    )

    summary = {
        'type': 'complete',
        'action': str(action),
        'total': total,
        'success_count': success_count,
        'error_count': error_count,
        'skipped_count': skipped_count,
        'dry_run': dry_run,
    }
    yield f'data: {json.dumps(summary, ensure_ascii=False)}\n\n'


async def _stream_bulk_execute_subscriptions(
    db: AsyncSession,
    sub_ids: list[int],
    action: BulkActionType,
    params: BulkActionParams,
    tariff: Tariff | None,
    dry_run: bool,
    admin_id: int,
):
    """Yield SSE events for each processed subscription, then a final summary."""
    total = len(sub_ids)
    success_count = 0
    error_count = 0
    skipped_count = 0

    for i, sid in enumerate(sub_ids):
        result = await _execute_for_subscription(db, sid, action, params, tariff, dry_run)

        if result.message in (get_texts('fa').t('ADMIN_BULK_SUBSCRIPTION_NOT_FOUND', ''), get_texts('fa').t('ADMIN_BULK_SUBSCRIPTION_USER_MISSING', '')):
            skipped_count += 1
        elif result.success:
            success_count += 1
        else:
            error_count += 1

        progress = {
            'type': 'progress',
            'current': i + 1,
            'total': total,
            'user_id': result.user_id,
            'subscription_id': sid,
            'success': result.success,
            'message': result.message,
            'username': result.username,
            'subscriptions': [s.model_dump() for s in result.subscriptions] if result.subscriptions else None,
        }
        yield f'data: {json.dumps(progress, ensure_ascii=False)}\n\n'

    logger.info(
        'Bulk action completed (streamed, subscription mode)',
        admin_id=admin_id,
        action=action,
        total=total,
        success_count=success_count,
        error_count=error_count,
        skipped_count=skipped_count,
        dry_run=dry_run,
    )

    summary = {
        'type': 'complete',
        'action': str(action),
        'total': total,
        'success_count': success_count,
        'error_count': error_count,
        'skipped_count': skipped_count,
        'dry_run': dry_run,
    }
    yield f'data: {json.dumps(summary, ensure_ascii=False)}\n\n'
