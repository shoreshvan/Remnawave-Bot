from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asyncio
import subprocess
import sys
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.database.models import FootballAnnouncement, FootballMatch
from app.services.football_announcements import deliver_batch, preview, queue


def test_selected_destinations_opt_out_deep_link_and_cancellation():
    # conftest stubs database drivers; the subprocess uses the real SQLite driver.
    subprocess.run([sys.executable, '-c', 'import runpy, sys; runpy.run_path(sys.argv[1], run_name="__main__")', __file__],
                   check=True, timeout=60)


async def exercise():
    settings.FOOTBALL_ANNOUNCEMENT_CHANNEL = '@test_channel'
    settings.CABINET_URL = 'https://cabinet.test/'
    engine = create_async_engine('sqlite+aiosqlite://')
    try:
        async with engine.begin() as conn:
            await conn.run_sync(FootballMatch.__table__.create)
            await conn.run_sync(FootballAnnouncement.__table__.create)
            await conn.exec_driver_sql('CREATE TABLE users(telegram_id INTEGER, status TEXT, football_alerts BOOLEAN)')
            await conn.exec_driver_sql("INSERT INTO users VALUES (1,'active',1),(2,'active',0),(3,'active',1)")
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as db:
            match = FootballMatch(home_team='A', away_team='B', status='open', starts_at=datetime.now(UTC)+timedelta(hours=1),
                                  prize_type='days', prize_value=1, max_winners=1)
            db.add(match)
            await db.commit()
            for _ in range(2):
                await queue(db, match.id, {'channel','subscribers'})
        async with engine.begin() as conn:
            await conn.exec_driver_sql('UPDATE users SET football_alerts=0 WHERE telegram_id=3')
        bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=7)), edit_message_text=AsyncMock())
        await deliver_batch(factory, bot)
        await deliver_batch(factory, bot)
        assert [call.args[0] for call in bot.send_message.await_args_list] == ['@test_channel','1']
        button = bot.send_message.await_args.kwargs['reply_markup'].inline_keyboard[0][0]
        assert button.url == f'https://cabinet.test/contests/football/{match.id}'
        async with factory() as db:
            saved = await db.get(FootballMatch, match.id)
            assert (await preview(db, saved))['counts'] == {'channel_sent':1, 'subscribers_sent':1, 'subscribers_skipped':1}
            saved.status = 'void'
            await db.commit()
        await deliver_batch(factory, bot)
        bot.edit_message_text.assert_awaited_once()
    finally:
        await engine.dispose()


if __name__ == '__main__':
    asyncio.run(exercise())
