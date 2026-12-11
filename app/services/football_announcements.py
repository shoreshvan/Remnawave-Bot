"""Prepare and deliver explicitly requested match announcements."""
from datetime import UTC, datetime, timedelta, timezone

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import String, cast, func, insert, literal, select

from app.config import settings
from app.database.models import FootballAnnouncement as Delivery, FootballMatch, User
from app.services.football_predictions import can_predict, prediction_deadline


def announcement_text(match):
    deadline = prediction_deadline(match.starts_at).astimezone(timezone(timedelta(hours=3, minutes=30)))
    unit = {'subscription': 'روز اشتراک هدیه', 'traffic': 'گیگابایت', 'days': 'روز اضافه'}[match.prize_type]
    mode = 'نتیجهٔ دقیق' if match.prediction_mode == 'exact' else 'برد یا مساوی'
    return (f'⚽ {match.title or "پیش‌بینی فوتبال"}\n{match.home_team} ـ {match.away_team}\n'
            f'پیش‌بینی {mode}\n🎁 هر برنده {match.prize_value} {unit} · {match.max_winners} برنده\n'
            f'⏳ پایان ثبت پیش‌بینی به وقت تهران: {deadline:%Y-%m-%d %H:%M}')


async def preview(db, match):
    counts = (await db.execute(select(Delivery.destination, Delivery.status, func.count())
              .where(Delivery.match_id == match.id).group_by(Delivery.destination, Delivery.status))).all()
    return {'text': announcement_text(match), 'channel': settings.FOOTBALL_ANNOUNCEMENT_CHANNEL,
            'channel_requested': match.channel_requested, 'subscribers_requested': match.subscribers_requested,
            'counts': {f'{dest}_{status}': count for dest, status, count in counts}}


async def queue(db, match_id, destinations):
    match = await db.scalar(select(FootballMatch).where(FootballMatch.id == match_id).with_for_update())
    if not match or match.status != 'open' or match.entries_closed or not can_predict(match.starts_at, datetime.now(UTC)):
        raise ValueError('مهلت اعلام این مسابقه بسته است.')
    if 'channel' in destinations and not match.channel_requested:
        if not settings.FOOTBALL_ANNOUNCEMENT_CHANNEL:
            raise ValueError('کانال اطلاع‌رسانی فوتبال تنظیم نشده است.')
        db.add(Delivery(match_id=match.id, destination='channel', chat_id=settings.FOOTBALL_ANNOUNCEMENT_CHANNEL))
        match.channel_requested = True
    if 'subscribers' in destinations and not match.subscribers_requested:
        recipients = select(literal(match.id), literal('subscribers'), cast(User.telegram_id, String), literal('queued')).where(
            User.football_alerts.is_(True), User.telegram_id.is_not(None), User.status == 'active')
        await db.execute(insert(Delivery).from_select(['match_id','destination','chat_id','status'], recipients))
        match.subscribers_requested = True
    await db.commit()


async def deliver_batch(factory, bot):
    # Commit each reservation before contacting Telegram. An ambiguous send stays marked for review.
    async with factory() as db:
        cancelled = (await db.execute(select(Delivery, FootballMatch).join(FootballMatch)
            .where(Delivery.destination == 'channel', Delivery.status == 'sent', FootballMatch.status == 'void')
            .limit(10).with_for_update(skip_locked=True))).all()
        for delivery, match in cancelled:
            try:
                await bot.edit_message_text('مسابقه لغو شد.\n\n' + announcement_text(match),
                        chat_id=delivery.chat_id, message_id=delivery.message_id, parse_mode=None)
                delivery.status = 'cancelled'
            except TelegramRetryAfter as exc:
                await db.commit()
                return exc.retry_after
            except (TelegramBadRequest, TelegramForbiddenError):
                delivery.status = 'edit_failed'
        await db.commit()
    for _ in range(25):
        async with factory() as db:
            row = await db.scalar(select(Delivery).where(Delivery.status == 'queued')
                                  .order_by(Delivery.match_id, Delivery.destination, Delivery.chat_id)
                                  .limit(1).with_for_update(skip_locked=True))
            if not row:
                return
            match = await db.get(FootballMatch, row.match_id)
            eligible = match.status == 'open' and not match.entries_closed and can_predict(match.starts_at, datetime.now(UTC))
            if eligible and row.destination == 'subscribers':
                eligible = await db.scalar(select(User.football_alerts).where(User.telegram_id == int(row.chat_id), User.status == 'active'))
            if not eligible:
                row.status = 'skipped'
                await db.commit()
                continue
            username = settings.get_bot_username() or (await bot.get_me()).username
            button = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='⚽ شرکت در پیش‌بینی',
                url=f'https://t.me/{username}?start=football_{match.id}')]])
            message, chat = announcement_text(match), row.chat_id
            row.status = 'sending'
            await db.commit()
            try:
                sent = await bot.send_message(chat, message, parse_mode=None, reply_markup=button)
            except TelegramRetryAfter as exc:
                row.status = 'queued'
                await db.commit()
                return exc.retry_after
            except (TelegramBadRequest, TelegramForbiddenError):
                row.status = 'failed'
            except Exception:
                row.status = 'unknown'
                await db.commit()
                raise
            else:
                row.message_id = sent.message_id
                row.status = 'sent'
            await db.commit()
