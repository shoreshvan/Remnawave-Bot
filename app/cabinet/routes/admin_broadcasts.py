"""Admin routes for broadcasts in cabinet."""

from datetime import UTC, datetime
from typing import Literal

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import ValidationError
from sqlalchemy import String, cast, distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import BroadcastHistory, PromoGroup, Subscription, SubscriptionStatus, Tariff, User
from app.handlers.admin.messages import get_target_users_count
from app.keyboards.admin import BROADCAST_BUTTONS, DEFAULT_BROADCAST_BUTTONS
from app.localization.texts import get_texts
from app.services.broadcast_audience import preview_audience_users, validate_audience
from app.services.broadcast_service import (
    EMAIL_TARGET_PROMO_GROUP_PREFIX,
    BroadcastConfig,
    BroadcastMediaConfig,
    EmailBroadcastConfig,
    broadcast_service,
    email_broadcast_service,
    parse_email_scoped_target,
)
from app.services.permission_service import PermissionService

from ..dependencies import get_cabinet_db, require_permission
from ..schemas.broadcasts import (
    BroadcastAudience,
    BroadcastAudiencePreviewRequest,
    BroadcastAudiencePreviewResponse,
    BroadcastAudiencePreviewUser,
    BroadcastAudienceUserSearchResponse,
    BroadcastButton,
    BroadcastButtonsResponse,
    BroadcastCreateRequest,
    BroadcastFilter,
    BroadcastFiltersResponse,
    BroadcastListResponse,
    BroadcastPreviewRequest,
    BroadcastPreviewResponse,
    BroadcastResponse,
    BroadcastTariffsResponse,
    CombinedBroadcastCreateRequest,
    EmailFilterItem,
    EmailFiltersResponse,
    EmailPreviewRequest,
    EmailPreviewResponse,
    EmailRenderRequest,
    EmailRenderResponse,
    TariffFilter,
    TariffForBroadcast,
)


logger = structlog.get_logger(__name__)

router = APIRouter(prefix='/admin/broadcasts', tags=['Cabinet Admin Broadcasts'])


# ============ Filter Labels ============

FILTER_LABELS = {
    'all': get_texts().t('BROADCAST_FILTER_ALL', 'Все пользователи'),
    'active': get_texts().t('BROADCAST_FILTER_ACTIVE', 'Активные подписки'),
    'trial': get_texts().t('BROADCAST_FILTER_TRIAL', 'Триальные'),
    'no': get_texts().t('BROADCAST_FILTER_NO_SUBSCRIPTION', 'Без подписки'),
    'expiring': get_texts().t('BROADCAST_FILTER_EXPIRING', 'Истекают (3 дня)'),
    'expired': get_texts().t('BROADCAST_FILTER_EXPIRED', 'Истекшие'),
    'zero': get_texts().t('BROADCAST_FILTER_ZERO_TRAFFIC', 'Нулевой трафик'),
    'active_zero': get_texts().t('BROADCAST_FILTER_ACTIVE_ZERO', 'Активные с нулевым трафиком'),
    'trial_zero': get_texts().t('BROADCAST_FILTER_TRIAL_ZERO', 'Триальные с нулевым трафиком'),
}

FILTER_GROUPS = {
    'all': 'basic',
    'active': 'subscription',
    'trial': 'subscription',
    'no': 'subscription',
    'expiring': 'subscription',
    'expired': 'subscription',
    'zero': 'traffic',
    'active_zero': 'traffic',
    'trial_zero': 'traffic',
}

CUSTOM_FILTER_LABELS = {
    'custom_today': get_texts().t('BROADCAST_FILTER_CUSTOM_TODAY', 'Регистрация сегодня'),
    'custom_week': get_texts().t('BROADCAST_FILTER_CUSTOM_WEEK', 'Регистрация за неделю'),
    'custom_month': get_texts().t('BROADCAST_FILTER_CUSTOM_MONTH', 'Регистрация за месяц'),
    'custom_active_today': get_texts().t('BROADCAST_FILTER_CUSTOM_ACTIVE_TODAY', 'Активны сегодня'),
    'custom_inactive_week': get_texts().t('BROADCAST_FILTER_CUSTOM_INACTIVE_WEEK', 'Неактивны 7+ дней'),
    'custom_inactive_month': get_texts().t('BROADCAST_FILTER_CUSTOM_INACTIVE_MONTH', 'Неактивны 30+ дней'),
    'custom_referrals': get_texts().t('BROADCAST_FILTER_CUSTOM_REFERRALS', 'Пришли по рефералу'),
    'custom_direct': get_texts().t('BROADCAST_FILTER_CUSTOM_DIRECT', 'Прямая регистрация'),
}

CUSTOM_FILTER_GROUPS = {
    'custom_today': 'registration',
    'custom_week': 'registration',
    'custom_month': 'registration',
    'custom_active_today': 'activity',
    'custom_inactive_week': 'activity',
    'custom_inactive_month': 'activity',
    'custom_referrals': 'source',
    'custom_direct': 'source',
}


# ============ Email Filter Labels ============

EMAIL_FILTER_LABELS = {
    'all_email': get_texts().t('BROADCAST_EMAIL_FILTER_ALL', 'Все с email'),
    'email_only': get_texts().t('BROADCAST_EMAIL_FILTER_EMAIL_ONLY', 'Только email-регистрация'),
    'telegram_with_email': get_texts().t('BROADCAST_EMAIL_FILTER_TELEGRAM_WITH_EMAIL', 'Telegram с email'),
    'active_email': get_texts().t('BROADCAST_EMAIL_FILTER_ACTIVE', 'С активной подпиской'),
    'expired_email': get_texts().t('BROADCAST_EMAIL_FILTER_EXPIRED', 'С истекшей подпиской'),
}

EMAIL_FILTER_GROUPS = {
    'all_email': 'basic',
    'email_only': 'auth_type',
    'telegram_with_email': 'auth_type',
    'active_email': 'subscription',
    'expired_email': 'subscription',
}

_FILTER_TRANSLATION_KEYS = {
    'all': 'BROADCAST_FILTER_ALL', 'active': 'BROADCAST_FILTER_ACTIVE', 'trial': 'BROADCAST_FILTER_TRIAL',
    'no': 'BROADCAST_FILTER_NO_SUBSCRIPTION', 'expiring': 'BROADCAST_FILTER_EXPIRING',
    'expired': 'BROADCAST_FILTER_EXPIRED', 'zero': 'BROADCAST_FILTER_ZERO_TRAFFIC',
    'active_zero': 'BROADCAST_FILTER_ACTIVE_ZERO', 'trial_zero': 'BROADCAST_FILTER_TRIAL_ZERO',
    **{key: f'BROADCAST_FILTER_{key.upper()}' for key in CUSTOM_FILTER_LABELS},
    'all_email': 'BROADCAST_EMAIL_FILTER_ALL', 'email_only': 'BROADCAST_EMAIL_FILTER_EMAIL_ONLY',
    'telegram_with_email': 'BROADCAST_EMAIL_FILTER_TELEGRAM_WITH_EMAIL',
    'active_email': 'BROADCAST_EMAIL_FILTER_ACTIVE', 'expired_email': 'BROADCAST_EMAIL_FILTER_EXPIRED',
}

_AUDIENCE_ERROR_KEYS = {
    'Invalid audience filter': 'ADMIN_BROADCAST_INVALID_FILTER',
    'Invalid date comparison': 'ADMIN_BROADCAST_INVALID_DATE_COMPARISON',
    'Invalid audience date': 'ADMIN_BROADCAST_INVALID_DATE',
    'Invalid audience comparison': 'ADMIN_BROADCAST_INVALID_COMPARISON',
    'Invalid traffic comparison': 'ADMIN_BROADCAST_INVALID_TRAFFIC_COMPARISON',
    'Invalid traffic amount': 'ADMIN_BROADCAST_INVALID_TRAFFIC_AMOUNT',
    'Invalid user filter': 'ADMIN_BROADCAST_INVALID_USER_FILTER',
    'Invalid tariff filter': 'ADMIN_BROADCAST_INVALID_TARIFF_FILTER',
    'Invalid promo group filter': 'ADMIN_BROADCAST_INVALID_PROMO_FILTER',
    'Invalid broadcast channel': 'ADMIN_BROADCAST_INVALID_CHANNEL',
}


def _audience_error(error: ValueError, language: str) -> str:
    message = str(error)
    key = _AUDIENCE_ERROR_KEYS.get(message, 'ADMIN_BROADCAST_INVALID_AUDIENCE')
    return get_texts(language or 'fa').t(key, 'Invalid broadcast audience')


# ============ Helper Functions ============


def _stored_audience(broadcast: BroadcastHistory) -> BroadcastAudience | None:
    """Условия из истории; устаревшая под новую схему запись не роняет список рассылок."""
    raw = getattr(broadcast, 'audience', None)
    if not raw:
        return None
    try:
        return BroadcastAudience.model_validate(raw)
    except ValidationError:
        logger.warning('Сохранённая аудитория рассылки не читается текущей схемой', broadcast_id=broadcast.id)
        return None


def _serialize_broadcast(broadcast: BroadcastHistory) -> BroadcastResponse:
    """Serialize broadcast to response model."""
    blocked = broadcast.blocked_count or 0
    progress = 0.0
    if broadcast.total_count > 0:
        progress = round((broadcast.sent_count + broadcast.failed_count + blocked) / broadcast.total_count * 100, 1)

    return BroadcastResponse(
        id=broadcast.id,
        target_type=broadcast.target_type,
        message_text=broadcast.message_text,
        has_media=broadcast.has_media,
        media_type=broadcast.media_type,
        media_file_id=broadcast.media_file_id,
        media_caption=broadcast.media_caption,
        total_count=broadcast.total_count,
        sent_count=broadcast.sent_count,
        failed_count=broadcast.failed_count,
        blocked_count=blocked,
        status=broadcast.status,
        admin_id=broadcast.admin_id,
        admin_name=broadcast.admin_name,
        created_at=broadcast.created_at,
        completed_at=broadcast.completed_at,
        progress_percent=progress,
        category=getattr(broadcast, 'category', 'system') or 'system',
        channel=getattr(broadcast, 'channel', 'telegram') or 'telegram',
        email_subject=getattr(broadcast, 'email_subject', None),
        email_html_content=getattr(broadcast, 'email_html_content', None),
        audience=_stored_audience(broadcast),
    )


async def _get_email_filter_count(db: AsyncSession, target: str) -> int:
    """Get count of email users matching the filter."""
    base_conditions = [
        User.email.isnot(None),
        User.email_verified == True,
        User.status == 'active',
    ]

    if target == 'all_email':
        query = select(func.count(User.id)).where(*base_conditions)

    elif target == 'email_only':
        query = select(func.count(User.id)).where(
            *base_conditions,
            User.auth_type == 'email',
        )

    elif target == 'telegram_with_email':
        query = select(func.count(User.id)).where(
            *base_conditions,
            User.auth_type == 'telegram',
            User.telegram_id.isnot(None),
        )

    elif target == 'active_email':
        query = (
            select(func.count(distinct(User.id)))
            .join(Subscription, User.id == Subscription.user_id)
            .where(
                *base_conditions,
                Subscription.status == SubscriptionStatus.ACTIVE.value,
            )
        )

    elif target == 'expired_email':
        query = (
            select(func.count(distinct(User.id)))
            .join(Subscription, User.id == Subscription.user_id)
            .where(
                *base_conditions,
                Subscription.status.in_(
                    [
                        SubscriptionStatus.EXPIRED.value,
                        SubscriptionStatus.DISABLED.value,
                    ]
                ),
            )
        )

    elif scoped := parse_email_scoped_target(target):
        kind, target_id = scoped
        column = User.promo_group_id if kind == 'promo_group' else User.id
        query = select(func.count(User.id)).where(*base_conditions, column == target_id)

    else:
        return 0

    result = await db.execute(query)
    return result.scalar() or 0


def _validate_email_target(target: str) -> bool:
    """Validate email target filter."""
    return target in EMAIL_FILTER_LABELS or parse_email_scoped_target(target) is not None


async def _ensure_email_scoped_target_exists(db: AsyncSession, target: str, language: str = 'fa') -> None:
    """Промогруппа/человек из таргета существуют, а у человека есть куда писать.

    Без проверки письмо «одному пользователю» без подтверждённой почты молча
    завершалось бы рассылкой на ноль адресатов.
    """
    scoped = parse_email_scoped_target(target)
    texts = get_texts(language or 'fa')
    if scoped is None:
        return
    kind, target_id = scoped
    if kind == 'promo_group':
        if await db.get(PromoGroup, target_id) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=texts.t('ADMIN_BROADCAST_PROMO_NOT_FOUND', 'Promo group not found'))
        return
    user = await db.get(User, target_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=texts.t('ADMIN_BROADCAST_USER_NOT_FOUND', 'User not found'))
    if not user.email or not user.email_verified:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=texts.t('ADMIN_BROADCAST_EMAIL_NOT_VERIFIED', 'User has no verified email'))
    if user.status != 'active':
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=texts.t('ADMIN_BROADCAST_USER_INACTIVE', 'User is not active'))


async def _get_tariff_user_counts(db: AsyncSession) -> dict:
    """Get count of active users per tariff."""
    result = await db.execute(
        select(Subscription.tariff_id, func.count(func.distinct(Subscription.user_id)).label('count'))
        .join(User, User.id == Subscription.user_id)
        .where(
            User.status == 'active',
            Subscription.status == SubscriptionStatus.ACTIVE.value,
        )
        .group_by(Subscription.tariff_id)
    )
    return {row.tariff_id: row.count for row in result.all()}


# Telegram: подпись к фото/видео/документу не длиннее 1024 символов (текстовое
# сообщение — до 4096). Проверяем на входе: иначе каждый получатель получает
# MEDIA_CAPTION_TOO_LONG, а админ — failed = total без объяснений.
_MEDIA_CAPTION_LIMIT = 1024


def _ensure_media_caption_fits(caption: str, language: str = 'fa') -> None:
    """Отклонить рассылку с медиа, чью подпись Telegram не примет."""
    from app.utils.message_patch import caption_exceeds_telegram_limit

    if caption_exceeds_telegram_limit(caption):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=get_texts(language or 'fa').t(
                'ADMIN_BROADCAST_MEDIA_CAPTION_TOO_LONG',
                'Media captions may contain at most {maximum} characters after formatting. Shorten the text or remove the media.',
            ).format(maximum=_MEDIA_CAPTION_LIMIT),
        )


def _validate_target(target: str, tariff_ids: set) -> bool:
    """Validate target value."""
    if target in FILTER_LABELS:
        return True
    if target in CUSTOM_FILTER_LABELS:
        return True
    if target.startswith('tariff_'):
        try:
            tariff_id = int(target.split('_')[1])
            return tariff_id in tariff_ids
        except (ValueError, IndexError):
            return False
    return False


def _validate_buttons(buttons: list[str]) -> bool:
    """Validate button keys."""
    return all(button in BROADCAST_BUTTONS for button in buttons)


# ============ Endpoints ============


@router.get('/filters', response_model=BroadcastFiltersResponse)
async def get_filters(
    admin: User = Depends(require_permission('broadcasts:read')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> BroadcastFiltersResponse:
    """Get all available filters with user counts."""
    texts = get_texts(getattr(admin, 'language', None) or 'fa')
    # Basic filters
    filters = []
    for key, label in FILTER_LABELS.items():
        try:
            count = await get_target_users_count(db, key)
        except Exception as e:
            logger.warning('Failed to get count for filter', key=key, error=e)
            count = 0
        filters.append(
            BroadcastFilter(
                key=key,
                label=texts.t(_FILTER_TRANSLATION_KEYS[key], label),
                count=count,
                group=FILTER_GROUPS.get(key),
            )
        )

    # Custom filters
    custom_filters = []
    for key, label in CUSTOM_FILTER_LABELS.items():
        try:
            count = await get_target_users_count(db, key)
        except Exception as e:
            logger.warning('Failed to get count for custom filter', key=key, error=e)
            count = 0
        custom_filters.append(
            BroadcastFilter(
                key=key,
                label=texts.t(_FILTER_TRANSLATION_KEYS[key], label),
                count=count,
                group=CUSTOM_FILTER_GROUPS.get(key),
            )
        )

    # Tariff filters
    tariff_counts = await _get_tariff_user_counts(db)
    result = await db.execute(select(Tariff).where(Tariff.is_active == True).order_by(Tariff.name))
    tariffs = result.scalars().all()

    tariff_filters = []
    for tariff in tariffs:
        tariff_filters.append(
            TariffFilter(
                key=f'tariff_{tariff.id}',
                label=tariff.name,
                tariff_id=tariff.id,
                count=tariff_counts.get(tariff.id, 0),
            )
        )

    return BroadcastFiltersResponse(
        filters=filters,
        tariff_filters=tariff_filters,
        custom_filters=custom_filters,
    )


@router.get('/tariffs', response_model=BroadcastTariffsResponse)
async def get_tariffs(
    admin: User = Depends(require_permission('broadcasts:read')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> BroadcastTariffsResponse:
    """Get tariffs for broadcast filtering."""
    tariff_counts = await _get_tariff_user_counts(db)
    result = await db.execute(select(Tariff).where(Tariff.is_active == True).order_by(Tariff.name))
    tariffs = result.scalars().all()

    return BroadcastTariffsResponse(
        tariffs=[
            TariffForBroadcast(
                id=t.id,
                name=t.name,
                filter_key=f'tariff_{t.id}',
                active_users_count=tariff_counts.get(t.id, 0),
            )
            for t in tariffs
        ]
    )


@router.get('/buttons', response_model=BroadcastButtonsResponse)
async def get_buttons(
    admin: User = Depends(require_permission('broadcasts:read')),
) -> BroadcastButtonsResponse:
    """Get available buttons for broadcasts."""
    default_buttons = set(DEFAULT_BROADCAST_BUTTONS)
    buttons = []
    for key, config in BROADCAST_BUTTONS.items():
        buttons.append(
            BroadcastButton(
                key=key,
                label=get_texts(getattr(admin, 'language', None) or 'fa').t(config['text_key'], config.get('default_text', key)),
                default=key in default_buttons,
            )
        )
    return BroadcastButtonsResponse(buttons=buttons)


@router.post('/preview', response_model=BroadcastPreviewResponse)
async def preview_broadcast(
    request: BroadcastPreviewRequest,
    admin: User = Depends(require_permission('broadcasts:read')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> BroadcastPreviewResponse:
    """Preview broadcast recipients count."""
    # Get tariff IDs for validation
    result = await db.execute(select(Tariff.id))
    tariff_ids = {row[0] for row in result.all()}

    if not _validate_target(request.target, tariff_ids):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=get_texts(getattr(admin, 'language', None) or 'fa').t('ADMIN_BROADCAST_INVALID_TARGET', 'Invalid target: {target}').format(target=request.target),
        )

    try:
        count = await get_target_users_count(db, request.target)
    except Exception as e:
        logger.error('Failed to get count for target', target=request.target, error=e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=get_texts(getattr(admin, 'language', None) or 'fa').t('ADMIN_BROADCAST_COUNT_FAILED', 'Failed to count recipients'),
        )

    return BroadcastPreviewResponse(target=request.target, count=count)


@router.post('/audience/preview', response_model=BroadcastAudiencePreviewResponse)
async def preview_audience(
    request: BroadcastAudiencePreviewRequest,
    admin: User = Depends(require_permission('broadcasts:read')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> BroadcastAudiencePreviewResponse:
    """Count and page through the recipients selected at this moment."""
    tariff_ids = set((await db.scalars(select(Tariff.id))).all())
    promo_group_ids = set((await db.scalars(select(PromoGroup.id))).all())
    try:
        validate_audience(request.audience, request.channel, tariff_ids, promo_group_ids)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_audience_error(exc, getattr(admin, 'language', None) or 'fa')) from exc
    count, page = await preview_audience_users(
        db, request.audience, request.channel, request.category, request.offset, request.limit
    )
    # Число получателей нужно любому, кто готовит рассылку, а список людей с их
    # Telegram ID и почтой — только тем, кому открыты карточки пользователей
    # (у роли Marketer есть broadcasts:*, но нет users:read).
    can_see_users, _reason = await PermissionService.check_permission(db, admin, 'users:read')
    if not can_see_users:
        page = []
    return BroadcastAudiencePreviewResponse(
        count=count,
        offset=request.offset,
        limit=request.limit,
        users=[
            BroadcastAudiencePreviewUser(
                id=user.id,
                username=user.username,
                first_name=user.first_name,
                last_name=user.last_name,
                telegram_id=user.telegram_id if request.channel == 'telegram' else None,
                email=user.email if request.channel == 'email' else None,
            )
            for user in page
        ],
    )


@router.get('/audience/users', response_model=BroadcastAudienceUserSearchResponse)
async def search_audience_users(
    field: Literal['telegram_id', 'telegram_username', 'email_user'],
    q: str = Query(..., min_length=1, max_length=100),
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    # Поиск по части ника/почты/ID выгружает людей из базы — это право на
    # карточки пользователей, а не только на рассылки.
    admin: User = Depends(require_permission('broadcasts:read', 'users:read')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> BroadcastAudienceUserSearchResponse:
    """Find a person by any part of Telegram ID, username, or email."""
    term = q.strip()
    if field == 'telegram_username':
        term = term.lstrip('@')
    if not term:
        return BroadcastAudienceUserSearchResponse(count=0, offset=offset, limit=limit, users=[])
    if field == 'telegram_id' and not term.isascii():
        return BroadcastAudienceUserSearchResponse(count=0, offset=offset, limit=limit, users=[])
    if field == 'telegram_id' and not term.isdigit():
        return BroadcastAudienceUserSearchResponse(count=0, offset=offset, limit=limit, users=[])

    escaped = term.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    pattern = f'%{escaped}%'
    column = {
        'telegram_id': cast(User.telegram_id, String),
        'telegram_username': User.username,
        'email_user': User.email,
    }[field]
    match = column.ilike(pattern, escape='\\')
    conditions = [column.is_not(None), match]
    query = select(User).where(*conditions).order_by(User.id)
    count = await db.scalar(select(func.count()).select_from(User).where(*conditions)) or 0
    users = (await db.scalars(query.offset(offset).limit(limit))).all()
    return BroadcastAudienceUserSearchResponse(
        count=count,
        offset=offset,
        limit=limit,
        users=[
            BroadcastAudiencePreviewUser(
                id=user.id,
                username=user.username,
                first_name=user.first_name,
                last_name=user.last_name,
                telegram_id=user.telegram_id,
                email=user.email,
            )
            for user in users
        ],
    )


@router.post('', response_model=BroadcastResponse, status_code=status.HTTP_201_CREATED)
async def create_broadcast(
    request: BroadcastCreateRequest,
    admin: User = Depends(require_permission('broadcasts:create')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> BroadcastResponse:
    """Create and start a broadcast."""
    texts = get_texts(getattr(admin, 'language', None) or 'fa')
    # Validate target
    result = await db.execute(select(Tariff.id))
    tariff_ids = {row[0] for row in result.all()}

    if not _validate_target(request.target, tariff_ids):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=texts.t('ADMIN_BROADCAST_INVALID_TARGET', 'Invalid target: {target}').format(target=request.target),
        )

    # Validate buttons
    if not _validate_buttons(request.selected_buttons):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=texts.t('ADMIN_BROADCAST_INVALID_BUTTON', 'Invalid button key'),
        )

    message_text = request.message_text.strip()
    if not message_text:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=texts.t('ADMIN_BROADCAST_EMPTY_MESSAGE', 'Message text must not be empty'),
        )

    media_payload = request.media

    if media_payload:
        _ensure_media_caption_fits(media_payload.caption or message_text, texts.language)

    # Create broadcast record
    broadcast = BroadcastHistory(
        target_type=request.target,
        message_text=message_text,
        has_media=media_payload is not None,
        media_type=media_payload.type if media_payload else None,
        media_file_id=media_payload.file_id if media_payload else None,
        media_caption=media_payload.caption if media_payload else None,
        total_count=0,
        sent_count=0,
        failed_count=0,
        status='queued',
        admin_id=admin.id,
        admin_name=admin.username or texts.t('ADMIN_BROADCAST_ADMIN_FALLBACK', 'Admin #{id}').format(id=admin.id),
        category=request.category,
    )
    db.add(broadcast)
    await db.commit()
    await db.refresh(broadcast)

    # Prepare media config
    media_config = None
    if media_payload:
        media_config = BroadcastMediaConfig(
            type=media_payload.type,
            file_id=media_payload.file_id,
            caption=media_payload.caption or message_text,
        )

    # Create broadcast config
    config = BroadcastConfig(
        target=request.target,
        message_text=message_text,
        selected_buttons=request.selected_buttons,
        media=media_config,
        initiator_name=admin.username or texts.t('ADMIN_BROADCAST_ADMIN_FALLBACK', 'Admin #{id}').format(id=admin.id),
        custom_buttons=[btn.model_dump() for btn in request.custom_buttons] if request.custom_buttons else None,
        category=request.category,
    )

    # Start broadcast
    await broadcast_service.start_broadcast(broadcast.id, config)
    await db.refresh(broadcast)

    logger.info(
        'Admin created broadcast for target', admin_id=admin.id, broadcast_id=broadcast.id, target=request.target
    )

    return _serialize_broadcast(broadcast)


@router.get('', response_model=BroadcastListResponse)
async def list_broadcasts(
    admin: User = Depends(require_permission('broadcasts:read')),
    db: AsyncSession = Depends(get_cabinet_db),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> BroadcastListResponse:
    """Get list of broadcasts with pagination."""
    total = await db.scalar(select(func.count(BroadcastHistory.id))) or 0

    result = await db.execute(
        select(BroadcastHistory).order_by(BroadcastHistory.created_at.desc()).offset(offset).limit(limit)
    )
    broadcasts = result.scalars().all()

    return BroadcastListResponse(
        items=[_serialize_broadcast(b) for b in broadcasts],
        total=int(total),
        limit=limit,
        offset=offset,
    )


# ============ Email Broadcast Endpoints ============


@router.get('/email-filters', response_model=EmailFiltersResponse)
async def get_email_filters(
    admin: User = Depends(require_permission('broadcasts:read')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> EmailFiltersResponse:
    """Get all available email filters with user counts."""
    texts = get_texts(getattr(admin, 'language', None) or 'fa')
    filters = []
    total_with_email = 0

    for key, label in EMAIL_FILTER_LABELS.items():
        try:
            count = await _get_email_filter_count(db, key)
        except Exception as e:
            logger.warning('Failed to get count for email filter', key=key, error=e)
            count = 0

        filters.append(
            EmailFilterItem(
                key=key,
                label=texts.t(_FILTER_TRANSLATION_KEYS[key], label),
                count=count,
                group=EMAIL_FILTER_GROUPS.get(key),
            )
        )

        # Track total with email (all_email filter)
        if key == 'all_email':
            total_with_email = count

    promo_group_filters: list[EmailFilterItem] = []
    try:
        promo_groups = (
            await db.execute(select(PromoGroup).order_by(PromoGroup.priority.desc(), PromoGroup.name))
        ).scalars()
        for group in promo_groups:
            key = f'{EMAIL_TARGET_PROMO_GROUP_PREFIX}{group.id}'
            promo_group_filters.append(
                EmailFilterItem(
                    key=key,
                    label=group.name,
                    count=await _get_email_filter_count(db, key),
                    group='promo_group',
                )
            )
    except Exception as e:
        logger.warning('Failed to list promo group email filters', error=e)

    return EmailFiltersResponse(
        filters=filters,
        total_with_email=total_with_email,
        promo_group_filters=promo_group_filters,
    )


@router.post('/email-preview', response_model=EmailPreviewResponse)
async def preview_email_broadcast(
    request: EmailPreviewRequest,
    admin: User = Depends(require_permission('broadcasts:read')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> EmailPreviewResponse:
    """Preview email broadcast recipients count."""
    if not _validate_email_target(request.target):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=get_texts(getattr(admin, 'language', None) or 'fa').t('ADMIN_BROADCAST_INVALID_EMAIL_TARGET', 'Invalid email target: {target}').format(target=request.target),
        )

    try:
        count = await _get_email_filter_count(db, request.target)
    except Exception as e:
        logger.error('Failed to get email count for target', target=request.target, error=e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=get_texts(getattr(admin, 'language', None) or 'fa').t('ADMIN_BROADCAST_EMAIL_COUNT_FAILED', 'Failed to count email recipients'),
        )

    return EmailPreviewResponse(target=request.target, count=count)


@router.post('/email-render', response_model=EmailRenderResponse)
async def render_email_broadcast(
    request: EmailRenderRequest,
    admin: User = Depends(require_permission('broadcasts:read')),
) -> EmailRenderResponse:
    """Письмо рассылки так, как его получит адресат.

    Фрагмент HTML встаёт в общую обёртку писем (сохранённую в редакторе
    шаблонов или встроенную), полный документ уходит как есть — ровно как при
    отправке, чтобы превью в кабинете не расходилось с письмом.
    """
    from app.cabinet.services.email_layout import refresh_email_layout_cache
    from app.services.broadcast_service import EmailBroadcastService, _EmailRecipient

    await refresh_email_layout_cache()
    recipient = _EmailRecipient(
        email=admin.email or 'user@example.com',
        user_name=admin.username or admin.first_name or 'User',
        user_id=admin.id,
        language=request.language or 'ru',
    )
    subject, body_html = EmailBroadcastService.render_email(request.subject, request.html_content, recipient)
    return EmailRenderResponse(subject=subject, body_html=body_html)


@router.post('/send', response_model=BroadcastResponse, status_code=status.HTTP_201_CREATED)
async def create_combined_broadcast(
    request: CombinedBroadcastCreateRequest,
    admin: User = Depends(require_permission('broadcasts:send')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> BroadcastResponse:
    """Create and start a combined broadcast (telegram/email/both)."""
    texts = get_texts(getattr(admin, 'language', None) or 'fa')
    # Get tariff IDs for target validation
    result = await db.execute(select(Tariff.id))
    tariff_ids = {row[0] for row in result.all()}

    if request.audience is not None:
        if request.channel == 'both':
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=texts.t('ADMIN_BROADCAST_SEPARATE_AUDIENCES', 'Use separate audiences for each channel'),
            )
        try:
            promo_group_ids = set((await db.scalars(select(PromoGroup.id))).all())
            validate_audience(request.audience, request.channel, tariff_ids, promo_group_ids)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_audience_error(exc, getattr(admin, 'language', None) or 'fa')) from exc
        # Preserve the existing profile-to-email flow: a direct message to one
        # user must fail clearly when their address is no longer deliverable.
        if request.channel == 'email' and len(request.audience.conditions) == 1:
            condition = request.audience.conditions[0]
            if condition.field == 'email_user' and condition.operator == 'eq':
                await _ensure_email_scoped_target_exists(db, f'user_{condition.value}', texts.language)
    elif not request.target:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=texts.t('ADMIN_BROADCAST_AUDIENCE_REQUIRED', 'Target or audience is required'))

    target = request.target or 'audience'

    admin_name = admin.username or texts.t('ADMIN_BROADCAST_ADMIN_FALLBACK', 'Admin #{id}').format(id=admin.id)

    # Validate based on channel
    if request.channel in ('telegram', 'both'):
        # Validate telegram target
        if request.audience is None and not _validate_target(target, tariff_ids):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=texts.t('ADMIN_BROADCAST_INVALID_TARGET', 'Invalid target: {target}').format(target=target),
            )

        # Validate telegram message
        if not request.message_text or not request.message_text.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=texts.t('ADMIN_BROADCAST_TELEGRAM_MESSAGE_REQUIRED', 'Message text is required for Telegram broadcast'),
            )

        # Та же граница, что у POST '' выше: именно этот эндпоинт использует кабинет.
        if request.media:
            _ensure_media_caption_fits(request.media.caption or request.message_text.strip(), texts.language)

        # Validate buttons
        if not _validate_buttons(request.selected_buttons):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=texts.t('ADMIN_BROADCAST_INVALID_BUTTON', 'Invalid button key'),
            )

    if request.channel in ('email', 'both'):
        # For email channel, target must be email filter or we use telegram target for 'both'
        if request.channel == 'email' and request.audience is None and not _validate_email_target(target):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=texts.t('ADMIN_BROADCAST_INVALID_EMAIL_TARGET', 'Invalid email target: {target}').format(target=target),
            )
        if request.channel == 'email' and request.audience is None:
            await _ensure_email_scoped_target_exists(db, target, texts.language)

        # Validate email fields
        if not request.email_subject or not request.email_subject.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=texts.t('ADMIN_BROADCAST_EMAIL_SUBJECT_REQUIRED', 'Email subject is required for email broadcast'),
            )

        if not request.email_html_content or not request.email_html_content.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=texts.t('ADMIN_BROADCAST_EMAIL_BODY_REQUIRED', 'Email HTML content is required for email broadcast'),
            )

    media_payload = request.media

    # Create broadcast record
    broadcast = BroadcastHistory(
        target_type=target,
        audience=request.audience.model_dump(mode='json') if request.audience else None,
        message_text=request.message_text.strip() if request.message_text else None,
        has_media=media_payload is not None,
        media_type=media_payload.type if media_payload else None,
        media_file_id=media_payload.file_id if media_payload else None,
        media_caption=media_payload.caption if media_payload else None,
        total_count=0,
        sent_count=0,
        failed_count=0,
        status='queued',
        admin_id=admin.id,
        admin_name=admin_name,
        category=request.category,
        channel=request.channel,
        email_subject=request.email_subject.strip() if request.email_subject else None,
        email_html_content=request.email_html_content.strip() if request.email_html_content else None,
    )
    db.add(broadcast)
    await db.commit()
    await db.refresh(broadcast)

    # Start broadcasts based on channel
    if request.channel in ('telegram', 'both'):
        # Prepare media config
        media_config = None
        if media_payload:
            media_config = BroadcastMediaConfig(
                type=media_payload.type,
                file_id=media_payload.file_id,
                caption=media_payload.caption or request.message_text,
            )

        # Create telegram broadcast config
        telegram_config = BroadcastConfig(
            target=target,
            audience=request.audience,
            message_text=request.message_text.strip(),
            selected_buttons=request.selected_buttons,
            media=media_config,
            initiator_name=admin_name,
            custom_buttons=[btn.model_dump() for btn in request.custom_buttons] if request.custom_buttons else None,
            category=request.category,
        )

        await broadcast_service.start_broadcast(broadcast.id, telegram_config)

    if request.channel in ('email', 'both'):
        # For 'both' channel, we use 'all_email' as default email target
        # since telegram target won't match email filters
        email_target = target if request.channel == 'email' else 'all_email'

        # Create email broadcast config
        email_config = EmailBroadcastConfig(
            target=email_target,
            audience=request.audience,
            email_subject=request.email_subject.strip(),
            email_html_content=request.email_html_content.strip(),
            initiator_name=admin_name,
            category=request.category,
        )

        await email_broadcast_service.start_broadcast(broadcast.id, email_config)

    await db.refresh(broadcast)

    logger.info(
        'Admin created broadcast for target',
        admin_id=admin.id,
        channel=request.channel,
        broadcast_id=broadcast.id,
        target=target,
    )

    return _serialize_broadcast(broadcast)


@router.get('/{broadcast_id}', response_model=BroadcastResponse)
async def get_broadcast(
    broadcast_id: int,
    admin: User = Depends(require_permission('broadcasts:read')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> BroadcastResponse:
    """Get broadcast details."""
    broadcast = await db.get(BroadcastHistory, broadcast_id)
    if not broadcast:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=get_texts(getattr(admin, 'language', None) or 'fa').t('ADMIN_BROADCAST_NOT_FOUND', 'Broadcast not found'),
        )
    return _serialize_broadcast(broadcast)


@router.post('/{broadcast_id}/stop', response_model=BroadcastResponse)
async def stop_broadcast(
    broadcast_id: int,
    admin: User = Depends(require_permission('broadcasts:send')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> BroadcastResponse:
    """Stop a running broadcast (telegram or email)."""
    broadcast = await db.get(BroadcastHistory, broadcast_id)
    if not broadcast:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=get_texts(getattr(admin, 'language', None) or 'fa').t('ADMIN_BROADCAST_NOT_FOUND', 'Broadcast not found'),
        )

    if broadcast.status not in {'queued', 'in_progress', 'cancelling'}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=get_texts(getattr(admin, 'language', None) or 'fa').t('ADMIN_BROADCAST_NOT_RUNNING', 'Broadcast is not running'),
        )

    # Try to stop both telegram and email broadcasts (one or both may be running)
    channel = getattr(broadcast, 'channel', 'telegram') or 'telegram'

    is_running = False
    if channel in ('telegram', 'both'):
        is_running = await broadcast_service.request_stop(broadcast_id) or is_running

    if channel in ('email', 'both'):
        is_running = await email_broadcast_service.request_stop(broadcast_id) or is_running

    if is_running:
        broadcast.status = 'cancelling'
    else:
        broadcast.status = 'cancelled'
        broadcast.completed_at = datetime.now(UTC)

    await db.commit()
    await db.refresh(broadcast)

    logger.info('Admin stopped broadcast', admin_id=admin.id, broadcast_id=broadcast_id)

    return _serialize_broadcast(broadcast)
