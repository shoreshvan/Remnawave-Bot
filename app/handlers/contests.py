"""Contest handlers for daily games."""

from datetime import UTC, datetime
import html

import structlog
from aiogram import Dispatcher, F, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database.crud.contest import get_active_rounds, get_attempt
from app.database.crud.subscription import get_active_subscriptions_by_user_id
from app.database.database import AsyncSessionLocal
from app.database.models import SubscriptionStatus
from app.keyboards.inline import get_back_keyboard
from app.localization.texts import get_texts
from app.services.contests.display import contest_display_name
from app.services.contests import (
    ContestAttemptService,
    get_game_strategy,
)
from app.states import ContestStates
from app.utils.decorators import auth_required, error_handler


logger = structlog.get_logger(__name__)

# Rate limiting storage
_rate_limits: dict = {}

# Service instance
_attempt_service = ContestAttemptService()


def _check_rate_limit(user_id: int, action: str, limit: int = 1, window_seconds: int = 5) -> bool:
    """Check if user exceeds rate limit for contest actions."""
    key = f'{user_id}_{action}'
    now = datetime.now(UTC).timestamp()

    if key not in _rate_limits:
        _rate_limits[key] = []

    # Clean old entries
    _rate_limits[key] = [t for t in _rate_limits[key] if now - t < window_seconds]

    if len(_rate_limits[key]) >= limit:
        return False

    _rate_limits[key].append(now)
    return True


def _validate_callback_data(data: str) -> list | None:
    """Validate and parse callback data safely."""
    if not data or not isinstance(data, str):
        return None

    parts = data.split('_')
    if len(parts) < 2 or parts[0] != 'contest':
        return None

    for part in parts:
        if not part or len(part) > 50:
            return None

    return parts


def _user_allowed(subscription) -> bool:
    """Check if user has active or trial subscription."""
    if not subscription:
        return False
    return subscription.status in {
        SubscriptionStatus.ACTIVE.value,
        SubscriptionStatus.TRIAL.value,
    }


async def _reply_not_eligible(callback: types.CallbackQuery, language: str):
    """Reply that user is not eligible to play."""
    texts = get_texts(language)
    await callback.answer(
        texts.t('CONTEST_NOT_ELIGIBLE', 'Игры доступны только с активной или триальной подпиской.'),
        show_alert=True,
    )


# ---------- Handlers ----------


async def _build_contests_menu_view(db: AsyncSession, db_user) -> tuple[str, types.InlineKeyboardMarkup] | None:
    """Build the contests menu (text, keyboard). Returns None if the user is not eligible."""
    texts = get_texts(db_user.language or 'fa')

    active_subs = await get_active_subscriptions_by_user_id(db, db_user.id)
    # For eligibility: pick best non-daily subscription (most days left)
    non_daily = [s for s in active_subs if not getattr(s, 'is_daily_tariff', False)]
    eligible = non_daily or active_subs
    subscription = max(eligible, key=lambda s: s.days_left) if eligible else None
    eligible_for_daily = _user_allowed(subscription)
    if not eligible_for_daily and not settings.FOOTBALL_PREDICTIONS_ENABLED:
        return None

    active_rounds = await get_active_rounds(db) if eligible_for_daily else []

    # Group by template, take one round per template
    unique_templates = {}
    for rnd in active_rounds:
        if not rnd.template or not rnd.template.is_enabled:
            continue
        tpl_slug = rnd.template.slug if rnd.template else ''
        if tpl_slug not in unique_templates:
            unique_templates[tpl_slug] = rnd

    buttons = []
    for tpl_slug, rnd in unique_templates.items():
        title = contest_display_name(rnd.template, db_user.language or 'fa') if rnd.template else tpl_slug
        buttons.append(
            [
                types.InlineKeyboardButton(
                    text=f'▶️ {title}',
                    callback_data=f'contest_play_{tpl_slug}_{rnd.id}',
                )
            ]
        )

    if not buttons:
        buttons.append(
            [
                types.InlineKeyboardButton(
                    text=texts.t('CONTEST_EMPTY', 'Сейчас игр нет'),
                    callback_data='noop',
                )
            ]
        )

    if settings.FOOTBALL_PREDICTIONS_ENABLED:
        buttons.append([types.InlineKeyboardButton(text='⚽ پیش‌بینی فوتبال', callback_data='football_list')])
    buttons.append([types.InlineKeyboardButton(text=texts.BACK, callback_data='back_to_menu')])

    return (
        texts.t('CONTEST_MENU_TITLE', '🎲 <b>Игры/Конкурсы</b>\nВыберите игру:'),
        types.InlineKeyboardMarkup(inline_keyboard=buttons),
    )


async def open_contests_menu_message(message: types.Message, db_user, db: AsyncSession) -> None:
    """Send the contests menu as a fresh message — entry point for the
    ``/contests`` command and the ``/start contests`` deep link (the channel
    announcement button opens the bot here, where the menu actually works)."""
    if not db_user:
        return
    view = await _build_contests_menu_view(db, db_user)
    texts = get_texts(db_user.language or 'fa')
    if view is None:
        await message.answer(
            texts.t('CONTEST_NOT_ELIGIBLE', 'Игры доступны только с активной или триальной подпиской.')
        )
        return
    text, keyboard = view
    await message.answer(text, reply_markup=keyboard)


@auth_required
@error_handler
async def cmd_contests(message: types.Message, db_user, db: AsyncSession):
    """`/contests` command: open the contests menu."""
    await open_contests_menu_message(message, db_user, db)


@auth_required
@error_handler
async def show_contests_menu(callback: types.CallbackQuery, db_user, db: AsyncSession):
    """Show menu with available contest games."""
    # Contests announced BEFORE the deep-link fix have this callback button on a
    # channel post, where a callback can't render a personal menu. Redirect the
    # clicker to open the bot instead — answerCallbackQuery accepts a
    # t.me/{bot}?start=... link, which lands on the cmd_start contests handler.
    chat = callback.message.chat if callback.message else None
    if chat is not None and chat.type != 'private':
        bot_username = settings.get_bot_username()
        if bot_username:
            await callback.answer(url=f'https://t.me/{bot_username}?start=contests')
            return

    view = await _build_contests_menu_view(db, db_user)
    if view is None:
        await _reply_not_eligible(callback, db_user.language or 'fa')
        return
    text, keyboard = view
    await callback.message.edit_text(text, reply_markup=keyboard)
    await callback.answer()


@auth_required
@error_handler
async def play_contest(callback: types.CallbackQuery, state: FSMContext, db_user, db: AsyncSession):
    """Start playing a specific contest."""
    texts = get_texts(db_user.language or 'fa')

    active_subs = await get_active_subscriptions_by_user_id(db, db_user.id)
    # For eligibility: pick best non-daily subscription (most days left)
    non_daily = [s for s in active_subs if not getattr(s, 'is_daily_tariff', False)]
    eligible = non_daily or active_subs
    subscription = max(eligible, key=lambda s: s.days_left) if eligible else None
    if not _user_allowed(subscription):
        await _reply_not_eligible(callback, db_user.language or 'fa')
        return

    # Rate limit check
    if not _check_rate_limit(db_user.id, 'contest_play', limit=2, window_seconds=10):
        await callback.answer(
            texts.t('CONTEST_TOO_FAST', 'Слишком быстро! Подождите.'),
            show_alert=True,
        )
        return

    # Validate callback data
    parts = _validate_callback_data(callback.data)
    if not parts or len(parts) < 4 or parts[1] != 'play':
        await callback.answer(texts.t('CALLBACK_INVALID_DATA'), show_alert=True)
        return

    round_id_str = parts[-1]
    try:
        round_id = int(round_id_str)
    except ValueError:
        await callback.answer(texts.t('CALLBACK_INVALID_DATA'), show_alert=True)
        return

    # Get round with template
    async with AsyncSessionLocal() as db2:
        active_rounds = await get_active_rounds(db2)
        round_obj = next((r for r in active_rounds if r.id == round_id), None)

        if not round_obj:
            await callback.answer(
                texts.t('CONTEST_ROUND_FINISHED', 'Раунд завершён или недоступен.'),
                show_alert=True,
            )
            return

        if not round_obj.template or not round_obj.template.is_enabled:
            await callback.answer(
                texts.t('CONTEST_DISABLED', 'Игра отключена.'),
                show_alert=True,
            )
            return

        # Check if user already played
        attempt = await get_attempt(db2, round_id, db_user.id)
        if attempt:
            await callback.answer(
                texts.t('CONTEST_ALREADY_PLAYED', 'У вас уже была попытка в этом раунде.'),
                show_alert=True,
            )
            return

        # Get game strategy and render
        tpl = round_obj.template
        strategy = get_game_strategy(tpl.slug)

        if not strategy:
            await callback.answer(
                texts.t('CONTEST_UNKNOWN', 'Тип конкурса не поддерживается.'),
                show_alert=True,
            )
            return

        render_result = strategy.render(
            round_id=round_obj.id,
            payload=round_obj.payload or {},
            language=db_user.language or 'fa',
        )

        # For text input games, create pending attempt and set FSM state
        if render_result.requires_text_input:
            await _attempt_service.create_pending_attempt(db2, round_obj.id, db_user.id)
            await state.set_state(ContestStates.waiting_for_answer)
            await state.update_data(contest_round_id=round_obj.id)

        await callback.message.edit_text(
            render_result.text,
            reply_markup=render_result.keyboard,
        )
        await callback.answer()


@auth_required
@error_handler
async def handle_pick(callback: types.CallbackQuery, db_user, db: AsyncSession):
    """Handle button pick in contest games."""
    texts = get_texts(db_user.language or 'fa')

    # Rate limit check
    if not _check_rate_limit(db_user.id, 'contest_pick', limit=1, window_seconds=3):
        await callback.answer(
            texts.t('CONTEST_TOO_FAST', 'Слишком быстро! Подождите.'),
            show_alert=True,
        )
        return

    # Validate callback data
    parts = _validate_callback_data(callback.data)
    if not parts or len(parts) < 4 or parts[1] != 'pick':
        await callback.answer(texts.t('CALLBACK_INVALID_DATA'), show_alert=True)
        return

    round_id_str = parts[2]
    pick = '_'.join(parts[3:])

    try:
        round_id = int(round_id_str)
    except ValueError:
        await callback.answer(texts.t('CALLBACK_INVALID_DATA'), show_alert=True)
        return

    # Re-check subscription
    active_subs = await get_active_subscriptions_by_user_id(db, db_user.id)
    # For eligibility: pick best non-daily subscription (most days left)
    non_daily = [s for s in active_subs if not getattr(s, 'is_daily_tariff', False)]
    eligible = non_daily or active_subs
    subscription = max(eligible, key=lambda s: s.days_left) if eligible else None
    if not _user_allowed(subscription):
        await callback.answer(
            texts.t('CONTEST_NOT_ELIGIBLE', 'Игра недоступна без активной подписки.'),
            show_alert=True,
        )
        return

    async with AsyncSessionLocal() as db2:
        active_rounds = await get_active_rounds(db2)
        round_obj = next((r for r in active_rounds if r.id == round_id), None)

        if not round_obj:
            await callback.answer(
                texts.t('CONTEST_ROUND_FINISHED', 'Раунд завершён.'),
                show_alert=True,
            )
            return

        # Process attempt using service
        result = await _attempt_service.process_button_attempt(
            db=db2,
            round_obj=round_obj,
            user_id=db_user.id,
            pick=pick,
            language=db_user.language or 'fa',
        )

        await callback.answer(result.message, show_alert=True)


@auth_required
@error_handler
async def handle_text_answer(message: types.Message, state: FSMContext, db_user, db: AsyncSession):
    """Handle text answer in contest games."""
    texts = get_texts(db_user.language or 'fa')

    data = await state.get_data()
    round_id = data.get('contest_round_id')
    if not round_id:
        await state.clear()
        return

    async with AsyncSessionLocal() as db2:
        active_rounds = await get_active_rounds(db2)
        round_obj = next((r for r in active_rounds if r.id == round_id), None)

        if not round_obj:
            await message.answer(
                texts.t('CONTEST_ROUND_FINISHED', 'Раунд завершён.'),
                reply_markup=get_back_keyboard(db_user.language or 'fa'),
            )
            await state.clear()
            return

        # Process attempt using service
        text_answer = (message.text or '').strip()
        result = await _attempt_service.process_text_attempt(
            db=db2,
            round_obj=round_obj,
            user_id=db_user.id,
            text_answer=text_answer,
            language=db_user.language or 'fa',
        )

        await message.answer(
            result.message,
            reply_markup=get_back_keyboard(db_user.language or 'fa'),
        )

    await state.clear()


@auth_required
@error_handler
async def football_list(callback: types.CallbackQuery, db_user, db: AsyncSession):
    if not settings.FOOTBALL_PREDICTIONS_ENABLED:
        await callback.answer('بازی غیرفعال است.', show_alert=True)
        return
    content, keyboard = await football_view(db_user, db)
    await callback.message.edit_text(content, reply_markup=keyboard)
    await callback.answer()


async def football_view(db_user, db, match_id=None):
    from sqlalchemy import select

    from app.database.models import FootballMatch, FootballPrediction
    from app.services.football_predictions import can_predict

    query = select(FootballMatch, FootballPrediction).outerjoin(
        FootballPrediction, (FootballPrediction.match_id == FootballMatch.id) &
        (FootballPrediction.user_id == db_user.id))
    if match_id is not None:
        query = query.where(FootballMatch.id == match_id)
    rows = (await db.execute(query.where(FootballMatch.archived.is_(False))
        .order_by(FootballMatch.starts_at.desc()).limit(10)
    )).all()
    lines = ['⚽ <b>پیش‌بینی فوتبال</b>']
    keyboard = []
    now = datetime.now(UTC)
    for match, prediction in rows:
        title = f'{html.escape(match.home_team)} - {html.escape(match.away_team)}'
        if match.title:
            title = f'{html.escape(match.title)} · {title}'
        labels = {'home': html.escape(match.home_team), 'away': html.escape(match.away_team), 'draw': 'مساوی'}
        choice = (prediction.exact_score or labels.get(prediction.choice, 'ثبت نشده')) if prediction else 'ثبت نشده'
        start = match.starts_at.astimezone(UTC)
        lines.append(f'\n<b>{title}</b> (شمارهٔ {match.id})\nشروع: {start:%Y-%m-%d %H:%M} UTC\nپیش‌بینی شما: {choice}')
        prize = {'days':'روز اضافه', 'traffic':'گیگابایت', 'subscription':'روز اشتراک هدیه'}[match.prize_type]
        lines.append(f'جایزه: {match.prize_value} {prize} برای {match.max_winners} نفر')
        if match.status == 'void':
            lines.append('مسابقه لغو شده است.')
        elif match.status == 'drawn':
            lines.append(f'نتیجه: {match.home_goals} - {match.away_goals}')
            if prediction:
                if prediction.is_winner:
                    lines.append('🎉 برنده شدید؛ جایزه تحویل شد.' if prediction.reward_status == 'delivered'
                                 else '🎉 برنده شدید؛ جایزه در انتظار تحویل است.')
                else:
                    lines.append('این بار برنده نشدید.')
        if match.status == 'open' and not match.entries_closed and can_predict(match.starts_at, now):
            if prediction:
                keyboard.append([types.InlineKeyboardButton(text=f'✏️ ویرایش پیش‌بینی {match.id}', callback_data=f'football_edit:{match.id}')])
                keyboard.append([types.InlineKeyboardButton(text=f'انصراف از مسابقه {match.id}', callback_data=f'football_leave:{match.id}')])
                continue
            if match.prediction_mode == 'exact':
                lines.append(f'برای ثبت یا ویرایش، اول گل میزبان و بعد گل مهمان را بفرستید: <code>/score {match.id} 2-1</code>')
                continue
            keyboard.append([
                types.InlineKeyboardButton(text=match.home_team, callback_data=f'football_pick:{match.id}:home'),
                types.InlineKeyboardButton(text=f'{match.id}: مساوی', callback_data=f'football_pick:{match.id}:draw'),
                types.InlineKeyboardButton(text=match.away_team, callback_data=f'football_pick:{match.id}:away'),
            ])
    if not rows:
        lines.append('\nمسابقه‌ای ثبت نشده است.')
    keyboard.append([types.InlineKeyboardButton(
        text='🔕 خاموش کردن اعلان مسابقه‌ها' if db_user.football_alerts else '🔔 اطلاع از مسابقه‌های جدید',
        callback_data=f'football_alert:{int(not db_user.football_alerts)}:{match_id or 0}')])
    keyboard.append([types.InlineKeyboardButton(text='بازگشت', callback_data='contests_menu')])
    return '\n'.join(lines), types.InlineKeyboardMarkup(inline_keyboard=keyboard)


@auth_required
@error_handler
async def football_leave(callback: types.CallbackQuery, db_user, db: AsyncSession):
    from app.services.football_predictions import withdraw_prediction
    if not settings.FOOTBALL_PREDICTIONS_ENABLED:
        await callback.answer('مسابقات غیرفعال است.')
        return
    action, raw_id = callback.data.split(':')
    match_id = int(raw_id)
    if action == 'football_leave':
        keyboard = types.InlineKeyboardMarkup(inline_keyboard=[[
            types.InlineKeyboardButton(text='تأیید انصراف', callback_data=f'football_withdraw:{match_id}'),
            types.InlineKeyboardButton(text='بازگشت', callback_data='football_list')]])
        await callback.message.edit_text(f'پیش‌بینی شما برای مسابقهٔ {match_id} حذف شود؟', reply_markup=keyboard)
    else:
        try:
            await withdraw_prediction(db, match_id, db_user.id)
            await db.commit()
        except ValueError:
            await db.rollback()
            await callback.answer('مهلت انصراف بسته شده است.', show_alert=True)
            return
        content, keyboard = await football_view(db_user, db, match_id)
        await callback.message.edit_text(content, reply_markup=keyboard)
    await callback.answer()


@auth_required
@error_handler
async def football_alert(callback: types.CallbackQuery, db_user, db: AsyncSession):
    if not settings.FOOTBALL_PREDICTIONS_ENABLED:
        await callback.answer('بازی غیرفعال است.')
        return
    _, enabled, match = callback.data.split(':')
    db_user.football_alerts = enabled == '1'
    await db.commit()
    content, keyboard = await football_view(db_user, db, int(match) or None)
    await callback.message.edit_text(content, reply_markup=keyboard)
    await callback.answer()


@auth_required
@error_handler
async def football_edit(callback: types.CallbackQuery, db_user, db: AsyncSession):
    from app.database.models import FootballMatch
    from app.services.football_predictions import can_predict
    match = await db.get(FootballMatch, int(callback.data.split(':')[1]))
    if not settings.FOOTBALL_PREDICTIONS_ENABLED or not match or match.entries_closed or match.status != 'open' or not can_predict(match.starts_at, datetime.now(UTC)):
        await callback.answer('مهلت ویرایش بسته است.', show_alert=True)
        return
    rows = []
    prompt = f'ویرایش پیش‌بینی {html.escape(match.home_team)} ـ {html.escape(match.away_team)}'
    if match.prediction_mode == 'exact':
        prompt += f'\nبرای ذخیرهٔ تغییرات: <code>/score_edit {match.id} 2-1</code>'
    else:
        rows.append([types.InlineKeyboardButton(text=name, callback_data=f'football_update:{match.id}:{value}')
                     for value, name in [('home', match.home_team), ('draw', 'مساوی'), ('away', match.away_team)]])
    rows.append([types.InlineKeyboardButton(text='بازگشت', callback_data='football_list')])
    await callback.message.edit_text(prompt, reply_markup=types.InlineKeyboardMarkup(inline_keyboard=rows))
    await callback.answer()


@auth_required
@error_handler
async def football_pick(callback: types.CallbackQuery, db_user, db: AsyncSession):
    from app.services.football_predictions import save_prediction

    if not settings.FOOTBALL_PREDICTIONS_ENABLED:
        await callback.answer('بازی غیرفعال است.', show_alert=True)
        return
    try:
        action, match_id, choice = (callback.data or '').split(':')
        await save_prediction(db, int(match_id), db_user.id, choice, editing=action=='football_update')
        await db.commit()
    except ValueError:
        await db.rollback()
        await callback.answer('ثبت پیش‌بینی ممکن نیست؛ مسابقه بسته شده یا معتبر نیست.', show_alert=True)
        return
    await callback.message.edit_text('پیش‌بینی شما ذخیره شد.', reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text='مشاهده و ویرایش پیش‌بینی', callback_data='football_list')]]))
    await callback.answer()


@auth_required
@error_handler
async def football_score(message: types.Message, db_user, db: AsyncSession):
    from app.services.football_predictions import save_prediction
    if not settings.FOOTBALL_PREDICTIONS_ENABLED:
        return
    try:
        command, match_id, score = (message.text or '').split()
        if '-' not in score:
            raise ValueError()
        prediction = await save_prediction(db, int(match_id), db_user.id, score,
                                           editing=command.split('@')[0] == '/score_edit')
        confirmed = prediction.exact_score
        await db.commit()
    except ValueError:
        await db.rollback()
        await message.answer('مسابقه و مهلت ثبت را بررسی کنید. نمونه: /score 1 2-1')
        return
    await message.answer(f'پیش‌بینی ثبت شد: {confirmed}')


def register_handlers(dp: Dispatcher):
    """Register contest handlers."""
    dp.callback_query.register(show_contests_menu, F.data == 'contests_menu')
    dp.callback_query.register(play_contest, F.data.startswith('contest_play_'))
    dp.callback_query.register(handle_pick, F.data.startswith('contest_pick_'))
    dp.callback_query.register(football_list, F.data == 'football_list')
    dp.callback_query.register(football_leave, F.data.startswith('football_leave:') | F.data.startswith('football_withdraw:'))
    dp.callback_query.register(football_alert, F.data.startswith('football_alert:'))
    dp.callback_query.register(football_pick, F.data.startswith('football_pick:'))
    dp.callback_query.register(football_pick, F.data.startswith('football_update:'))
    dp.callback_query.register(football_edit, F.data.startswith('football_edit:'))
    dp.message.register(handle_text_answer, ContestStates.waiting_for_answer)
    dp.message.register(cmd_contests, Command('contests'))
    dp.message.register(football_score, Command('score', 'score_edit'))
