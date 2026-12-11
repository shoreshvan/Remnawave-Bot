"""Administrator commands for manually managed football matches."""

import html
from datetime import UTC, datetime

from aiogram import Dispatcher, F, types
from aiogram.filters import Command
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cabinet.routes.football import MatchCreateRequest
from app.database.models import FootballMatch
from app.services.football_predictions import settle_match
from app.utils.decorators import admin_required, error_handler


HELP = (
    '⚽ <b>مدیریت پیش‌بینی فوتبال</b>\n\n'
    'ساخت مسابقه (زمان با منطقهٔ زمانی):\n'
    '<code>/football_create تیم میزبان | تیم مهمان | 2027-01-15T20:00:00+03:30 | days | 3 | 2</code>\n'
    'پس از تعداد برنده، نوع پیش‌بینی outcome یا exact را بنویسید. برای اشتراک، نوع جایزه subscription، مقدار آن تعداد روز و فیلد آخر شناسهٔ تعرفه است.\n'
    '<code>/football_create الف | ب | 2027-01-15T20:00:00+03:30 | subscription | 7 | 2 | exact | 3</code>\n\n'
    '<code>/football_matches</code> فهرست مسابقه‌ها\n'
    '<code>/football_result شناسه گل_میزبان گل_مهمان</code> ثبت نتیجه و قرعه\n'
    '<code>/football_void شناسه</code> لغو مسابقه\n'
    'نتیجه پس از ثبت نهایی است. ورود فقط بعد از پایان واقعی مسابقه انجام شود.'
)


def parse_create(text: str) -> MatchCreateRequest:
    parts = [part.strip() for part in text.split('|')]
    if len(parts) not in (6, 7, 8):
        raise ValueError('شش مقدار با | جدا کنید')
    home, away, start, prize, value, winners = parts[:6]
    body = MatchCreateRequest(
        home_team=home, away_team=away, starts_at=datetime.fromisoformat(start),
        prize_type=prize, prize_value=int(value), max_winners=int(winners),
        prediction_mode=parts[6] if len(parts) >= 7 else 'outcome',
        gift_tariff_id=int(parts[7]) if len(parts) == 8 else None,
    )
    if body.home_team.casefold() == body.away_team.casefold():
        raise ValueError('نام دو تیم باید متفاوت باشد')
    return body


@admin_required
@error_handler
async def football_help(callback: types.CallbackQuery):
    await callback.message.edit_text(HELP, reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text='بازگشت', callback_data='admin_contests')]
    ]))
    await callback.answer()


@admin_required
@error_handler
async def create_match(message: types.Message, db: AsyncSession):
    try:
        body = parse_create((message.text or '').partition(' ')[2])
    except (ValueError, ValidationError):
        await message.answer('اطلاعات نامعتبر است. قالب نمونه:\n' + HELP)
        return
    if body.gift_tariff_id is not None:
        from app.database.models import Tariff
        tariff = await db.get(Tariff, body.gift_tariff_id)
        if tariff is None or tariff.is_daily:
            await message.answer('برای هدیه، شناسهٔ یک تعرفهٔ غیرروزانهٔ موجود را وارد کنید.')
            return
    match = FootballMatch(**body.model_dump(), status='open')
    db.add(match)
    await db.flush()
    match_id = match.id
    await db.commit()
    await message.answer(f'مسابقه با شناسهٔ <code>{match_id}</code> ثبت شد.')
    await show_announcement_preview(message, match)


async def show_announcement_preview(message, match):
    from app.config import settings
    from app.services.football_announcements import announcement_text
    options = [('اعلان برای اعضای داوطلب', 'subscribers')]
    if settings.FOOTBALL_ANNOUNCEMENT_CHANNEL:
        options += [('اعلان در کانال', 'channel'), ('اعلان در هر دو', 'both')]
    buttons = [[types.InlineKeyboardButton(text=label, callback_data=f'fannounce:{match.id}:{dest}')]
               for label, dest in options]
    await message.answer('پیش‌نمایش اعلان\n\n' + announcement_text(match), parse_mode=None,
                         reply_markup=types.InlineKeyboardMarkup(inline_keyboard=buttons))


@admin_required
@error_handler
async def announce_match(callback: types.CallbackQuery, db: AsyncSession):
    from app.config import settings
    from app.services.football_announcements import queue
    if not settings.FOOTBALL_PREDICTIONS_ENABLED:
        await callback.answer('فوتبال غیرفعال است.')
        return
    _, match_id, dest = callback.data.split(':')
    if dest not in ('both', 'subscribers', 'channel'):
        return
    try:
        await queue(db, int(match_id), {'channel','subscribers'} if dest=='both' else {dest})
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer('درخواست اعلام ثبت شد.', show_alert=True)


@admin_required
@error_handler
async def list_matches(message: types.Message, db: AsyncSession):
    matches = (await db.scalars(select(FootballMatch).where(FootballMatch.archived.is_(False)).order_by(FootballMatch.id.desc()).limit(15))).all()
    lines = ['⚽ <b>مسابقه‌ها</b>']
    for match in matches:
        teams = f'{html.escape(match.home_team)} - {html.escape(match.away_team)}'
        start = match.starts_at.astimezone(UTC)
        lines.append(f'\n<code>{match.id}</code> | {teams}\n{start:%Y-%m-%d %H:%M} UTC | {match.status}')
    await message.answer('\n'.join(lines) if matches else 'مسابقه‌ای ثبت نشده است.')


@admin_required
@error_handler
async def result(message: types.Message, db: AsyncSession):
    try:
        match_id, home, away = map(int, (message.text or '').split()[1:])
        if not (0 <= home <= 99 and 0 <= away <= 99):
            raise ValueError('invalid score')
        await settle_match(db, match_id, home, away)
        await db.commit()
    except ValueError:
        await db.rollback()
        await message.answer('نتیجه معتبر نیست یا مسابقه قبلاً تعیین تکلیف شده است.')
        return
    await message.answer('نتیجه ثبت و قرعه انجام شد؛ جایزه‌ها در صف تحویل هستند.')


@admin_required
@error_handler
async def void(message: types.Message, db: AsyncSession):
    try:
        match_id = int((message.text or '').split()[1])
    except (ValueError, IndexError):
        await message.answer('شناسهٔ مسابقه را وارد کنید.')
        return
    match = await db.scalar(select(FootballMatch).where(FootballMatch.id == match_id).with_for_update())
    if not match or match.status not in {'open', 'void'}:
        await db.rollback()
        await message.answer('مسابقه پیدا نشد یا قبلاً تعیین تکلیف شده است.')
        return
    match.status = 'void'
    await db.commit()
    await message.answer('مسابقه لغو شد.')


def register_handlers(dp: Dispatcher):
    dp.callback_query.register(announce_match, F.data.startswith('fannounce:'))
    dp.callback_query.register(football_help, F.data == 'admin_football')
    dp.message.register(create_match, Command('football_create'))
    dp.message.register(list_matches, Command('football_matches'))
    dp.message.register(result, Command('football_result'))
    dp.message.register(void, Command('football_void'))
