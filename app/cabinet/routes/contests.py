"""Contests routes for cabinet - user participation in games/contests."""

import random
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database.crud.contest import (
    create_attempt,
    get_active_rounds,
    get_attempt,
    increment_winner_count,
)
from app.database.crud.subscription import get_active_subscriptions_by_user_id, get_subscription_by_user_id
from app.database.models import SubscriptionStatus, User


async def _resolve_subscription_for_prize(db, user_id: int):
    """Resolve best subscription for applying contest prize (days/traffic)."""
    if settings.is_multi_tariff_enabled():
        active_subs = await get_active_subscriptions_by_user_id(db, user_id)
        # Prefer non-daily with most days left
        non_daily = [s for s in active_subs if not (s.tariff and getattr(s.tariff, 'is_daily', False))]
        eligible = non_daily or active_subs
        return max(eligible, key=lambda s: s.days_left) if eligible else None
    return await get_subscription_by_user_id(db, user_id)


from app.localization.texts import get_texts
from app.services.contests.display import contest_display_description, contest_display_name
from app.services.contest_rotation_service import (
    GAME_ANAGRAM,
    GAME_BLITZ,
    GAME_CIPHER,
    GAME_EMOJI,
    GAME_LOCKS,
    GAME_QUEST,
    GAME_SERVER,
)

from ..dependencies import get_cabinet_db, get_current_cabinet_user


logger = structlog.get_logger(__name__)

router = APIRouter(prefix='/contests', tags=['Cabinet Contests'])


# ============ Schemas ============


class ContestInfo(BaseModel):
    """Contest/game info."""

    id: int
    slug: str
    name: str
    description: str | None = None
    prize_type: str
    prize_value: str
    is_available: bool
    already_played: bool = False


class ContestGameData(BaseModel):
    """Data for playing a contest game."""

    round_id: int
    game_type: str
    game_data: dict[str, Any]
    instructions: str


class ContestAnswerRequest(BaseModel):
    """Request to submit contest answer."""

    round_id: int
    answer: str


class ContestResult(BaseModel):
    """Result of contest attempt."""

    is_winner: bool
    message: str
    prize_type: str | None = None
    prize_value: str | None = None


# ============ Helpers ============


def _user_allowed(subscription) -> bool:
    """Check if user is allowed to participate in contests."""
    if not subscription:
        return False
    return subscription.status in {
        SubscriptionStatus.ACTIVE.value,
        SubscriptionStatus.TRIAL.value,
        SubscriptionStatus.LIMITED.value,
    }


async def _award_prize(
    db: AsyncSession, user_id: int, prize_type: str, prize_value: str, language: str = 'fa'
) -> str:
    """Award prize to winner."""
    if prize_type == 'days':
        try:
            days = int(prize_value)
        except ValueError:
            return get_texts(language).t('CABINET_CONTESTS_ERROR_INVALID_PRIZE_VALUE', 'Error: invalid prize value')

        subscription = await _resolve_subscription_for_prize(db, user_id)
        if not subscription:
            return get_texts(language).t('CABINET_CONTESTS_ERROR_SUBSCRIPTION_NOT_FOUND', 'Error: subscription not found')

        # Оверлей грейса, осевший в подписке (v4.10–4.11), — не её срок: вернуть до расчёта.
        from app.services.grace_access_echo import undo_grace_overlay_echo

        await undo_grace_overlay_echo(db, subscription)
        subscription.end_date = subscription.end_date + timedelta(days=days)
        subscription.updated_at = datetime.now(UTC)
        # Условия тарифа на новый срок: база тарифа + активные докупки.
        from app.database.crud.subscription import reconcile_tariff_traffic_limit

        await reconcile_tariff_traffic_limit(db, subscription)
        await db.commit()
        await db.refresh(subscription)

        logger.info('🎁 Extended subscription for user by days (contest prize)', user_id=user_id, days=days)
        return get_texts(language).t(
            'CABINET_CONTESTS_PRIZE_DAYS_APPLIED', 'Subscription extended by {days} days'
        ).format(days=days)

    if prize_type == 'balance':
        from app.database.crud.user import get_user_by_id

        try:
            amount = float(prize_value)
        except ValueError:
            return get_texts(language).t('CABINET_CONTESTS_ERROR_INVALID_PRIZE_VALUE', 'Error: invalid prize value')

        user = await get_user_by_id(db, user_id)
        if not user:
            return get_texts(language).t('CABINET_CONTESTS_ERROR_USER_NOT_FOUND', 'Error: user not found')

        from app.database.crud.user import lock_user_for_update

        user = await lock_user_for_update(db, user)
        user.balance_kopeks += int(round(amount * 100))
        await db.commit()
        await db.refresh(user)

        logger.info('🎁 Added to balance for user (contest prize)', amount=amount, user_id=user_id)
        return get_texts(language).t(
            'CABINET_CONTESTS_PRIZE_BALANCE_APPLIED', 'Balance increased by {amount}'
        ).format(amount=get_texts(language).format_price(int(round(amount * 100)), round_kopeks=False) if language == 'fa' else amount)

    logger.warning('Unknown prize type', prize_type=prize_type)
    return get_texts(language).t(
        'CABINET_CONTESTS_PRIZE_TYPE_UNSUPPORTED', "Prize type '{prize_type}' not supported"
    ).format(prize_type=prize_type)


# ============ Routes ============


class ContestsCountResponse(BaseModel):
    """Count of available contests."""

    count: int
    football_enabled: bool = False


@router.get('/count', response_model=ContestsCountResponse)
async def get_contests_count(
    user: User = Depends(get_current_cabinet_user),
    db: AsyncSession = Depends(get_cabinet_db),
):
    """Get count of contests available for the user."""
    football_count = 0
    if settings.FOOTBALL_PREDICTIONS_ENABLED:
        from sqlalchemy import func, select
        from app.database.models import FootballMatch
        football_count = await db.scalar(select(func.count(FootballMatch.id)).where(
            FootballMatch.status == 'open', FootballMatch.archived.is_(False), FootballMatch.entries_closed.is_(False),
            FootballMatch.starts_at > datetime.now(UTC) + timedelta(minutes=5)))
    subscription = await _resolve_subscription_for_prize(db, user.id)

    if not _user_allowed(subscription):
        return ContestsCountResponse(count=football_count, football_enabled=settings.FOOTBALL_PREDICTIONS_ENABLED)

    active_rounds = await get_active_rounds(db)

    # Count unique available contests (not yet played)
    count = 0
    seen_templates = set()
    for rnd in active_rounds:
        if not rnd.template or not rnd.template.is_enabled:
            continue
        tpl_slug = rnd.template.slug if rnd.template else ''
        if tpl_slug in seen_templates:
            continue
        seen_templates.add(tpl_slug)

        # Check if user already played this round
        attempt = await get_attempt(db, rnd.id, user.id)
        if not attempt:
            count += 1

    return ContestsCountResponse(count=count + football_count, football_enabled=settings.FOOTBALL_PREDICTIONS_ENABLED)


@router.get('', response_model=list[ContestInfo])
async def get_contests(
    user: User = Depends(get_current_cabinet_user),
    db: AsyncSession = Depends(get_cabinet_db),
):
    """Get list of available contests/games."""
    subscription = await _resolve_subscription_for_prize(db, user.id)

    if not _user_allowed(subscription):
        if settings.FOOTBALL_PREDICTIONS_ENABLED:
            return []
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=get_texts(user.language or 'fa').t(
                'CABINET_CONTESTS_SUBSCRIPTION_REQUIRED',
                'Contests are only available for users with active or trial subscriptions',
            ),
        )

    active_rounds = await get_active_rounds(db)

    # Group by template to avoid duplicates
    unique_templates = {}
    for rnd in active_rounds:
        if not rnd.template or not rnd.template.is_enabled:
            continue
        tpl_slug = rnd.template.slug if rnd.template else ''
        if tpl_slug not in unique_templates:
            unique_templates[tpl_slug] = rnd

    contests = []
    cabinet_texts = get_texts(user.language or 'fa')
    for tpl_slug, rnd in unique_templates.items():
        # Check if user already played this round
        attempt = await get_attempt(db, rnd.id, user.id)
        tpl_slug_key = ((rnd.template.slug if rnd.template else tpl_slug) or '').upper()
        if rnd.template and tpl_slug_key:
            if cabinet_texts.language == 'fa':
                tpl_name = contest_display_name(rnd.template, 'fa')
                tpl_description = contest_display_description(rnd.template, 'fa')
            else:
                tpl_name = cabinet_texts.t(f'CONTEST_TEMPLATE_{tpl_slug_key}_NAME', rnd.template.name)
                tpl_description = (
                    cabinet_texts.t(f'CONTEST_TEMPLATE_{tpl_slug_key}_DESC', rnd.template.description)
                    if rnd.template.description
                    else None
                )
        else:
            tpl_name = rnd.template.name if rnd.template else tpl_slug
            tpl_description = rnd.template.description if rnd.template else None

        contests.append(
            ContestInfo(
                id=rnd.id,
                slug=tpl_slug,
                name=tpl_name,
                description=tpl_description,
                prize_type=rnd.template.prize_type if rnd.template else 'days',
                prize_value=rnd.template.prize_value if rnd.template else '1',
                is_available=True,
                already_played=attempt is not None,
            )
        )

    return contests


@router.get('/{round_id}', response_model=ContestGameData)
async def get_contest_game(
    round_id: int,
    user: User = Depends(get_current_cabinet_user),
    db: AsyncSession = Depends(get_cabinet_db),
):
    """Get game data for a specific contest round."""
    subscription = await _resolve_subscription_for_prize(db, user.id)

    if not _user_allowed(subscription):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=get_texts(user.language or 'fa').t(
                'CABINET_CONTESTS_SUBSCRIPTION_REQUIRED',
                'Contests are only available for users with active or trial subscriptions',
            ),
        )

    active_rounds = await get_active_rounds(db)
    round_obj = next((r for r in active_rounds if r.id == round_id), None)

    if not round_obj:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=get_texts(user.language or 'fa').t('CABINET_CONTESTS_ROUND_NOT_FOUND', 'Contest round not found or already finished'),
        )

    if not round_obj.template or not round_obj.template.is_enabled:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=get_texts(user.language or 'fa').t('CABINET_CONTESTS_DISABLED', 'This contest is disabled'),
        )

    # Check if already played
    attempt = await get_attempt(db, round_id, user.id)
    if attempt:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=get_texts(user.language or 'fa').t('CABINET_CONTESTS_ALREADY_PLAYED', 'You have already played this round'),
        )

    tpl = round_obj.template
    game_type = tpl.slug
    game_data = {}
    instructions = ''

    if game_type == GAME_QUEST:
        rows = round_obj.payload.get('rows', 3)
        cols = round_obj.payload.get('cols', 3)
        secret = random.randint(0, rows * cols - 1)
        game_data = {
            'rows': rows,
            'cols': cols,
            'secret': secret,
            'grid_size': rows * cols,
        }
        instructions = get_texts(user.language or 'fa').t(
            'CABINET_CONTESTS_INSTRUCTIONS_QUEST', 'Select one of the nodes in the grid. Find the hidden server!'
        )

    elif game_type == GAME_LOCKS:
        total = round_obj.payload.get('total', 20)
        secret = random.randint(0, total - 1)
        game_data = {
            'total': total,
            'secret': secret,
        }
        instructions = get_texts(user.language or 'fa').t(
            'CABINET_CONTESTS_INSTRUCTIONS_LOCKS', 'Find the unlocked button among the locks!'
        )

    elif game_type == GAME_SERVER:
        flags = round_obj.payload.get('flags') or []
        shuffled_flags = flags.copy()
        random.shuffle(shuffled_flags)
        game_data = {
            'flags': shuffled_flags,
        }
        instructions = get_texts(user.language or 'fa').t('CABINET_CONTESTS_INSTRUCTIONS_SERVER', 'Choose a server by clicking on a flag!')

    elif game_type == GAME_CIPHER:
        question = round_obj.payload.get('question', '')
        game_data = {
            'question': question,
            'input_type': 'text',
        }
        instructions = get_texts(user.language or 'fa').t(
            'CABINET_CONTESTS_INSTRUCTIONS_CIPHER', 'Decrypt the cipher and enter the answer!'
        )

    elif game_type == GAME_EMOJI:
        question = round_obj.payload.get('question', '🤔')
        emoji_list = question.split()
        random.shuffle(emoji_list)
        game_data = {
            'question': ' '.join(emoji_list),
            'input_type': 'text',
        }
        instructions = get_texts(user.language or 'fa').t('CABINET_CONTESTS_INSTRUCTIONS_EMOJI', 'Guess the service by emojis!')

    elif game_type == GAME_ANAGRAM:
        letters = round_obj.payload.get('letters', '')
        game_data = {
            'letters': letters,
            'input_type': 'text',
        }
        instructions = get_texts(user.language or 'fa').t('CABINET_CONTESTS_INSTRUCTIONS_ANAGRAM', 'Make a word from the given letters!')

    elif game_type == GAME_BLITZ:
        game_data = {
            'button_text': get_texts(user.language or 'fa').t('CABINET_CONTESTS_BLITZ_BUTTON', "I'm here!"),
        }
        instructions = get_texts(user.language or 'fa').t('CABINET_CONTESTS_INSTRUCTIONS_BLITZ', 'Click the button as fast as you can!')

    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=get_texts(user.language or 'fa').t('CABINET_CONTESTS_UNKNOWN_TYPE', 'Unknown contest type'),
        )

    return ContestGameData(
        round_id=round_id,
        game_type=game_type,
        game_data=game_data,
        instructions=instructions,
    )


@router.post('/{round_id}/answer', response_model=ContestResult)
async def submit_contest_answer(
    round_id: int,
    request: ContestAnswerRequest,
    user: User = Depends(get_current_cabinet_user),
    db: AsyncSession = Depends(get_cabinet_db),
):
    """Submit answer for a contest round."""
    subscription = await _resolve_subscription_for_prize(db, user.id)

    if not _user_allowed(subscription):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=get_texts(user.language or 'fa').t(
                'CABINET_CONTESTS_SUBSCRIPTION_REQUIRED',
                'Contests are only available for users with active or trial subscriptions',
            ),
        )

    active_rounds = await get_active_rounds(db)
    round_obj = next((r for r in active_rounds if r.id == round_id), None)

    if not round_obj:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=get_texts(user.language or 'fa').t('CABINET_CONTESTS_ROUND_NOT_FOUND', 'Contest round not found or already finished'),
        )

    # Check if already played
    attempt = await get_attempt(db, round_id, user.id)
    if attempt:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=get_texts(user.language or 'fa').t('CABINET_CONTESTS_ALREADY_PLAYED', 'You have already played this round'),
        )

    tpl = round_obj.template
    answer = request.answer
    is_winner = False

    # Determine if winner based on game type
    if tpl.slug == GAME_SERVER:
        flags = round_obj.payload.get('flags') or []
        secret_idx = round_obj.payload.get('secret_idx')
        correct_flag = flags[secret_idx] if secret_idx is not None and secret_idx < len(flags) else ''
        is_winner = answer == correct_flag

    elif tpl.slug in {GAME_QUEST, GAME_LOCKS}:
        try:
            parts = answer.split('_')
            if len(parts) >= 2:
                idx = int(parts[0])
                secret = int(parts[1])
                is_winner = idx == secret
        except (ValueError, IndexError):
            is_winner = False

    elif tpl.slug == GAME_BLITZ:
        is_winner = answer.lower() == 'blitz'

    elif tpl.slug in {GAME_CIPHER, GAME_EMOJI, GAME_ANAGRAM}:
        correct = (round_obj.payload.get('answer') or '').upper()
        is_winner = correct and answer.upper() == correct

    # Record attempt
    await create_attempt(db, round_id=round_obj.id, user_id=user.id, answer=str(answer), is_winner=is_winner)

    if is_winner:
        await increment_winner_count(db, round_obj)
        prize_text = await _award_prize(db, user.id, tpl.prize_type, tpl.prize_value, user.language or 'fa')
        return ContestResult(
            is_winner=True,
            message=get_texts(user.language or 'fa').t(
                'CABINET_CONTESTS_WINNER_MESSAGE', '🎉 Congratulations! You won! {prize_text}'
            ).format(prize_text=prize_text),
            prize_type=tpl.prize_type,
            prize_value=tpl.prize_value,
        )
    lose_messages = {
        GAME_QUEST: [
            get_texts(user.language or 'fa').t('CABINET_CONTESTS_LOSE_QUEST_1', 'Empty node'),
            get_texts(user.language or 'fa').t('CABINET_CONTESTS_LOSE_QUEST_2', 'Wrong server'),
            get_texts(user.language or 'fa').t('CABINET_CONTESTS_LOSE_QUEST_3', 'Try another'),
        ],
        GAME_LOCKS: [
            get_texts(user.language or 'fa').t('CABINET_CONTESTS_LOSE_LOCKS_1', 'Locked'),
            get_texts(user.language or 'fa').t('CABINET_CONTESTS_LOSE_LOCKS_2', 'No access'),
            get_texts(user.language or 'fa').t('CABINET_CONTESTS_LOSE_LOCKS_3', 'Try again'),
        ],
        GAME_SERVER: [
            get_texts(user.language or 'fa').t('CABINET_CONTESTS_LOSE_SERVER_1', 'Server overloaded'),
            get_texts(user.language or 'fa').t('CABINET_CONTESTS_LOSE_SERVER_2', 'No response'),
            get_texts(user.language or 'fa').t('CABINET_CONTESTS_LOSE_SERVER_3', 'Try tomorrow'),
        ],
    }
    messages = lose_messages.get(
        tpl.slug,
        [
            get_texts(user.language or 'fa').t('CABINET_CONTESTS_LOSE_DEFAULT_1', 'Incorrect'),
            get_texts(user.language or 'fa').t('CABINET_CONTESTS_LOSE_DEFAULT_2', 'Try again next round'),
        ],
    )
    return ContestResult(
        is_winner=False,
        message=random.choice(messages),
    )
