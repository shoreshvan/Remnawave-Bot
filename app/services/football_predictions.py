"""Domain rules for the initial football prediction game.

Persistence and reward delivery must enforce these rules under a database lock.
"""

import secrets
from collections.abc import Iterable
from datetime import datetime, timedelta
from enum import StrEnum


class MatchOutcome(StrEnum):
    HOME = 'home'
    DRAW = 'draw'
    AWAY = 'away'


def prediction_deadline(starts_at: datetime) -> datetime:
    if starts_at.utcoffset() is None:
        raise ValueError('Match start must include a timezone')
    return starts_at - timedelta(minutes=5)


def can_predict(starts_at: datetime, now: datetime) -> bool:
    if now.utcoffset() is None:
        raise ValueError('Current time must include a timezone')
    return now < prediction_deadline(starts_at)


def match_outcome(home_goals: int, away_goals: int) -> MatchOutcome:
    if isinstance(home_goals, bool) or isinstance(away_goals, bool):
        raise ValueError('Scores must be non-negative integers')
    if not isinstance(home_goals, int) or not isinstance(away_goals, int) or min(home_goals, away_goals) < 0:
        raise ValueError('Scores must be non-negative integers')
    if home_goals > away_goals:
        return MatchOutcome.HOME
    if home_goals < away_goals:
        return MatchOutcome.AWAY
    return MatchOutcome.DRAW


def choose_winners(eligible_user_ids: Iterable[int], winner_count: int) -> list[int]:
    """Choose without replacement using OS-backed randomness; not a public proof."""
    if winner_count < 1:
        raise ValueError('Winner count must be positive')
    candidates = list(eligible_user_ids)
    if len(candidates) != len(set(candidates)):
        raise ValueError('Each eligible user must appear only once')
    return secrets.SystemRandom().sample(candidates, min(winner_count, len(candidates)))


async def lock_open_match(db, match_id: int):
    from sqlalchemy import func, select

    from app.database.models import FootballMatch, FootballPrediction

    match = await db.scalar(select(FootballMatch).where(FootballMatch.id == match_id).with_for_update())
    if match is None:
        raise ValueError('Match not found')
    # Read database time after acquiring the lock: a request waiting at the
    # deadline must not be accepted based on an earlier application timestamp.
    clock = func.clock_timestamp() if db.get_bind().dialect.name == 'postgresql' else func.current_timestamp()
    now = await db.scalar(select(clock))
    if now.utcoffset() is None:
        from datetime import UTC

        now = now.replace(tzinfo=UTC)
    if match.status != 'open' or getattr(match, 'entries_closed', False) is True or not can_predict(match.starts_at, now):
        raise ValueError('Prediction is closed')
    return match


async def withdraw_prediction(db, match_id: int, user_id: int):
    from sqlalchemy import delete
    from app.database.models import FootballPrediction

    await lock_open_match(db, match_id)
    await db.execute(delete(FootballPrediction).where(
        FootballPrediction.match_id == match_id, FootballPrediction.user_id == user_id))


async def save_prediction(db, match_id: int, user_id: int, choice: str, *, editing: bool | None = None,
                          previous_choice: str | None = None):
    from sqlalchemy import select
    from app.database.models import FootballPrediction

    match = await lock_open_match(db, match_id)
    score = None
    if getattr(match, 'prediction_mode', 'outcome') == 'exact':
        import re
        if not re.fullmatch(r'\d{1,2}-\d{1,2}', choice):
            raise ValueError('Enter home-away score')
        home, away = map(int, choice.split('-'))
        score = f'{home}-{away}'
        outcome = match_outcome(home, away)
    else:
        outcome = MatchOutcome(choice)
    prediction = await db.scalar(
        select(FootballPrediction).where(
            FootballPrediction.match_id == match_id, FootballPrediction.user_id == user_id
        )
    )
    if editing is not None and editing != (prediction is not None):
        raise ValueError('Reopen the match to create or edit the prediction')
    if previous_choice is not None and (prediction.exact_score or prediction.choice) != previous_choice:
        raise ValueError('Prediction changed since the edit began')
    if prediction is None:
        prediction = FootballPrediction(match_id=match_id, user_id=user_id, choice=outcome.value)
        db.add(prediction)
    else:
        prediction.choice = outcome.value
    prediction.exact_score = score
    await db.flush()
    return prediction


async def settle_match(db, match_id: int, home_goals: int, away_goals: int):
    """Freeze an administrator-confirmed result and choose winners once.

    Prize delivery is a separate operation; winners remain pending until it succeeds.
    The caller commits both the result and winner records in one transaction.
    """
    from sqlalchemy import func, select

    from app.database.models import FootballMatch, FootballPrediction

    outcome = match_outcome(home_goals, away_goals)
    match = await db.scalar(select(FootballMatch).where(FootballMatch.id == match_id).with_for_update())
    if match is None:
        raise ValueError('Match not found')
    if match.status == 'drawn':
        if (match.home_goals, match.away_goals) != (home_goals, away_goals):
            raise ValueError('Result already recorded')
        return match
    if match.status != 'open':
        raise ValueError('Match is not open')
    clock = func.clock_timestamp() if db.get_bind().dialect.name == 'postgresql' else func.current_timestamp()
    now = await db.scalar(select(clock))
    if now.utcoffset() is None:
        from datetime import UTC

        now = now.replace(tzinfo=UTC)
    if now < match.starts_at:
        raise ValueError('Match has not started')
    predictions = list((await db.scalars(
        select(FootballPrediction).where(
            FootballPrediction.match_id == match_id,
            FootballPrediction.exact_score == f'{home_goals}-{away_goals}'
            if getattr(match, 'prediction_mode', 'outcome') == 'exact' else FootballPrediction.choice == outcome.value
        )
    )).all())
    winners = set(choose_winners((p.user_id for p in predictions), match.max_winners))
    for prediction in predictions:
        if prediction.user_id in winners:
            prediction.is_winner = True
            prediction.reward_status = 'pending'
    match.home_goals = home_goals
    match.away_goals = away_goals
    match.status = 'drawn'
    await db.flush()
    return match


async def apply_days_reward(db, prediction_id: int) -> int:
    """Apply a day prize atomically; the caller commits before panel delivery.

    Applied and delivered prizes return their original target and are never
    extended again. A missing eligible subscription leaves the prize pending.
    """
    from sqlalchemy import select

    from app.database.crud.subscription import extend_subscription, get_active_subscriptions_by_user_id
    from app.database.models import FootballMatch, FootballPrediction, User

    reference = await db.get(FootballPrediction, prediction_id)
    if reference is None:
        raise ValueError('Prize not found')
    await db.execute(select(User.id).where(User.id == reference.user_id).with_for_update())
    prediction = await db.scalar(
        select(FootballPrediction).where(FootballPrediction.id == prediction_id)
        .with_for_update().execution_options(populate_existing=True)
    )
    if not prediction or not prediction.is_winner or not prediction.reward_status:
        raise ValueError('Prize not found')
    if prediction.reward_status in {'applied', 'delivered'}:
        if prediction.reward_subscription_id is None:
            raise ValueError('Prize subscription no longer exists')
        return prediction.reward_subscription_id
    match = await db.get(FootballMatch, prediction.match_id)
    if match is None or match.status != 'drawn' or match.prize_type != 'days':
        raise ValueError('Prize is not a day reward')
    subscriptions = await get_active_subscriptions_by_user_id(db, prediction.user_id)
    eligible = [s for s in subscriptions if not (s.tariff and s.tariff.is_daily)]
    if not eligible:
        raise ValueError('No eligible non-daily subscription')
    subscription = max(eligible, key=lambda s: (s.days_left, s.id))
    await extend_subscription(
        db, subscription, match.prize_value, commit=False, convert_trial=False,
        deactivate_other_trials=False, reset_used_traffic=False,
    )
    prediction.reward_subscription_id = subscription.id
    prediction.reward_status = 'applied'
    await db.flush()
    return subscription.id


async def apply_traffic_reward(db, prediction_id: int) -> int:
    """Apply traffic using the normal accounting lease and a single DB commit."""
    from sqlalchemy import select

    from app.database.crud.subscription import get_active_subscriptions_by_user_id
    from app.database.models import FootballMatch, FootballPrediction
    from app.services.traffic_purchase_service import add_subscription_traffic, prepare_traffic_purchase

    reference = await db.get(FootballPrediction, prediction_id)
    if not reference or not reference.is_winner or not reference.reward_status:
        raise ValueError('Prize not found')
    if reference.reward_status in {'applied', 'delivered'}:
        if reference.reward_subscription_id is None:
            raise ValueError('Prize subscription no longer exists')
        return reference.reward_subscription_id
    match = await db.get(FootballMatch, reference.match_id)
    if not match or match.status != 'drawn' or match.prize_type != 'traffic':
        raise ValueError('Prize is not a traffic reward')
    subscriptions = await get_active_subscriptions_by_user_id(db, reference.user_id)
    eligible = [s for s in subscriptions if s.traffic_limit_gb > 0]
    if not eligible:
        raise ValueError('No eligible limited-traffic subscription')
    target = max(eligible, key=lambda s: (s.days_left, s.id))
    target, panel = await prepare_traffic_purchase(db, target, requested_gb=match.prize_value)
    # Preflight acquires the accounting/user lease before the reward lock.
    prediction = await db.scalar(
        select(FootballPrediction).where(FootballPrediction.id == prediction_id)
        .with_for_update().execution_options(populate_existing=True)
    )
    if not prediction or not prediction.is_winner:
        raise ValueError('Prize not found')
    if prediction.reward_status in {'applied', 'delivered'}:
        if prediction.reward_subscription_id is None:
            raise ValueError('Prize subscription no longer exists')
        return prediction.reward_subscription_id
    if prediction.reward_status != 'pending' or prediction.user_id != target.user_id:
        raise ValueError('Prize is no longer pending')
    await add_subscription_traffic(db, target, match.prize_value, panel=panel, commit=False)
    prediction.reward_subscription_id = target.id
    prediction.reward_status = 'applied'
    await db.flush()
    return target.id


async def apply_subscription_reward(db, prediction_id):
    from sqlalchemy import select
    from app.database.models import FootballMatch, FootballPrediction, User, Tariff
    from app.database.crud.subscription import create_paid_subscription, get_active_subscriptions_by_user_id
    from app.database.crud.server_squad import get_effective_tariff_squad_uuids

    ref = await db.get(FootballPrediction, prediction_id)
    if ref is None:
        raise ValueError('Prize not found')
    await db.execute(select(User.id).where(User.id == ref.user_id).with_for_update())
    prize = await db.scalar(select(FootballPrediction).where(FootballPrediction.id == prediction_id)
                            .with_for_update().execution_options(populate_existing=True))
    if not prize or not prize.is_winner or prize.reward_status != 'pending':
        return None
    match = await db.get(FootballMatch, prize.match_id)
    if match.status != 'drawn' or match.prize_type != 'subscription':
        raise ValueError('Invalid subscription prize')
    if await get_active_subscriptions_by_user_id(db, prize.user_id):
        return None  # Keep the separate pending entitlement until all active subscriptions end.
    tariff = await db.get(Tariff, match.gift_tariff_id)
    if not tariff or tariff.is_daily:
        raise ValueError('Gift requires a non-daily tariff')
    sub = await create_paid_subscription(db, prize.user_id, match.prize_value,
        traffic_limit_gb=tariff.traffic_limit_gb, device_limit=tariff.device_limit,
        connected_squads=await get_effective_tariff_squad_uuids(db, tariff.allowed_squads),
        tariff_id=tariff.id, commit=False)
    sub.autopay_enabled = False
    prize.reward_subscription_id = sub.id
    prize.reward_status = 'applied'
    await db.flush()
    return sub.id


async def sync_applied_reward(session_factory, prediction_id: int) -> bool:
    """Retry panel synchronization without ever applying the entitlement twice."""
    from sqlalchemy import select

    from app.database.crud.subscription import get_subscription_by_id_for_user
    from app.database.models import FootballMatch, FootballPrediction
    from app.services.subscription_service import SubscriptionService

    async with session_factory() as db:
        prediction = await db.get(FootballPrediction, prediction_id)
        if prediction is None or not prediction.is_winner:
            raise ValueError('Prize not found')
        if prediction.reward_status == 'delivered':
            return True
        if prediction.reward_status != 'applied' or prediction.reward_subscription_id is None:
            raise ValueError('Prize has not been applied')
        subscription_id = prediction.reward_subscription_id
        match = await db.get(FootballMatch, prediction.match_id)
        if match is None:
            raise ValueError('Match not found')
        gift = match.prize_type == 'subscription'
        user_id = prediction.user_id
        subscription = await get_subscription_by_id_for_user(db, subscription_id, user_id)
        if subscription is None:
            raise ValueError('Prize subscription no longer exists')
        service = SubscriptionService()
        result = await (service.create_remnawave_user(db, subscription) if gift
                        else service.update_remnawave_user(db, subscription))
        if result is None:
            await db.rollback()
            return False
        # The panel update may commit internally; reacquire and recheck the row.
        prediction = await db.scalar(
            select(FootballPrediction).where(FootballPrediction.id == prediction_id)
            .with_for_update().execution_options(populate_existing=True)
        )
        if prediction and prediction.reward_status == 'applied' and prediction.reward_subscription_id == subscription_id:
            prediction.reward_status = 'delivered'
            await db.commit()
            return True
        return bool(prediction and prediction.reward_status == 'delivered')


async def process_pending_rewards(session_factory) -> None:
    """Apply and synchronize outstanding prizes; each winner has its own transaction."""
    import structlog
    from sqlalchemy import select

    from app.database.models import FootballMatch, FootballPrediction

    logger = structlog.get_logger(__name__)
    last_id = 0
    while True:
        async with session_factory() as db:
            rows = (await db.execute(
                select(FootballPrediction.id, FootballPrediction.reward_status, FootballMatch.prize_type)
                .join(FootballMatch, FootballMatch.id == FootballPrediction.match_id)
                .where(FootballPrediction.id > last_id, FootballPrediction.is_winner.is_(True),
                       FootballPrediction.reward_status.in_(['pending', 'applied']))
                .order_by(FootballPrediction.id).limit(100)
            )).all()
        if not rows:
            return
        for prediction_id, state, prize_type in rows:
            last_id = prediction_id
            try:
                if state == 'pending':
                    async with session_factory() as db:
                        if prize_type == 'days':
                            await apply_days_reward(db, prediction_id)
                        elif prize_type == 'traffic':
                            await apply_traffic_reward(db, prediction_id)
                        elif prize_type == 'subscription':
                            if await apply_subscription_reward(db, prediction_id) is None:
                                continue
                        else:
                            raise ValueError('Unsupported prize type')
                        await db.commit()
                if not await sync_applied_reward(session_factory, prediction_id):
                    logger.warning('Football prize panel synchronization pending', prediction_id=prediction_id)
            except Exception:
                logger.exception('Football prize processing failed; will retry', prediction_id=prediction_id)


async def process_football_notifications(session_factory, bot) -> None:
    """Send result and confirmed reward messages; retry unsent messages later."""
    import html

    import structlog
    from sqlalchemy import and_, or_, select

    from app.database.models import FootballMatch, FootballPrediction, User

    logger = structlog.get_logger(__name__)
    last_id = 0
    pending = or_(
        and_(FootballMatch.status.in_(['drawn', 'void']), FootballPrediction.result_notified_at.is_(None)),
        and_(FootballPrediction.reward_status == 'delivered', FootballPrediction.reward_notified_at.is_(None)),
    )
    while True:
        async with session_factory() as db:
            ids = (await db.scalars(
                select(FootballPrediction.id)
                .join(FootballMatch, FootballMatch.id == FootballPrediction.match_id)
                .join(User, User.id == FootballPrediction.user_id)
                .where(FootballPrediction.id > last_id, User.telegram_id.is_not(None), pending)
                .order_by(FootballPrediction.id).limit(100)
            )).all()
        if not ids:
            return
        for prediction_id in ids:
            last_id = prediction_id
            try:
                async with session_factory() as db:
                    prediction = await db.scalar(
                        select(FootballPrediction).where(FootballPrediction.id == prediction_id)
                        .with_for_update(skip_locked=True).execution_options(populate_existing=True)
                    )
                    if prediction is None:
                        continue
                    match = await db.get(FootballMatch, prediction.match_id)
                    user = await db.get(User, prediction.user_id)
                    if not match or not user or not user.telegram_id:
                        continue
                    title = f'{html.escape(match.home_team)} - {html.escape(match.away_team)}'
                    from datetime import UTC

                    if prediction.result_notified_at is None and match.status in {'drawn', 'void'}:
                        if match.status == 'void':
                            message = f'⚽ مسابقهٔ {title} لغو شد.'
                        else:
                            result = f'{match.home_goals} - {match.away_goals}'
                            outcome = 'شما برنده شدید؛ جایزه در حال بررسی است.' if prediction.is_winner else 'این بار برنده نشدید.'
                            if prediction.is_winner and match.prize_type == 'subscription':
                                outcome = (
                                    f'شما برندهٔ اشتراک هدیهٔ {match.prize_value} روزه شدید. '
                                    'اگر اشتراک فعال دارید، هدیه پس از پایان آن فعال می‌شود. '
                                    'پیام فعال‌سازی را جداگانه دریافت می‌کنید.'
                                )
                            message = f'⚽ نتیجهٔ {title}: {result}\n{outcome}'
                        await bot.send_message(user.telegram_id, message, parse_mode='HTML')
                        prediction.result_notified_at = datetime.now(UTC)
                        await db.commit()
                        continue
                    if prediction.reward_status == 'delivered' and prediction.reward_notified_at is None:
                        message = f'🎁 جایزهٔ مسابقهٔ {title} به اشتراک شما اعمال شد.'
                        if match.prize_type == 'subscription':
                            from app.database.crud.subscription import get_subscription_by_id_for_user
                            sub = await get_subscription_by_id_for_user(db, prediction.reward_subscription_id, user.id)
                            message = f'🎁 اشتراک هدیهٔ {match.prize_value} روزهٔ مسابقهٔ {title} فعال شد.'
                            if sub and sub.subscription_url:
                                message += '\nلینک اتصال: ' + html.escape(sub.subscription_url)
                            else:
                                message += '\nاز بخش اشتراک‌های من می‌توانید اطلاعات اتصال را ببینید.'
                        await bot.send_message(user.telegram_id, message, parse_mode='HTML')
                        prediction.reward_notified_at = datetime.now(UTC)
                        await db.commit()
            except Exception:
                logger.exception('Football notification failed; will retry', prediction_id=prediction_id)
