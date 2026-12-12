"""Exercise the prediction and draw against a real, isolated SQLite database."""

import subprocess
import sys


def test_prediction_and_draw_round_trip():
    code = '''
import asyncio
from datetime import UTC, datetime, timedelta
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy import select
from app.database.models import FootballMatch, FootballPrediction
from app.services.football_predictions import save_prediction, settle_match, withdraw_prediction
from app.cabinet.routes.football import delete_match, list_matches
from types import SimpleNamespace

async def main():
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(FootballMatch.__table__.create)
        await conn.run_sync(FootballPrediction.__table__.create)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        match = FootballMatch(home_team='A', away_team='B', starts_at=datetime.now(UTC)+timedelta(hours=1),
                              status='open', prize_type='days', prize_value=1, max_winners=1)
        db.add(match)
        await db.commit()
        match_id = match.id
        await save_prediction(db, match_id, 7, 'draw')
        await save_prediction(db, match_id, 7, 'home')
        await db.commit()
        match.starts_at = datetime.now(UTC)-timedelta(hours=2)
        await db.commit()
        await settle_match(db, match_id, 2, 0)
        await db.commit()
        await settle_match(db, match_id, 2, 0)
        await db.commit()
        rows = (await db.scalars(select(FootballPrediction))).all()
        assert len(rows) == 1 and rows[0].choice == 'home'
        assert rows[0].is_winner and rows[0].reward_status == 'pending'
        exact = FootballMatch(home_team='C', away_team='D', starts_at=datetime.now(UTC)+timedelta(hours=1),
                              status='open', prediction_mode='exact', prize_type='days', prize_value=1, max_winners=5)
        db.add(exact)
        await db.flush()
        await save_prediction(db, exact.id, 7, '2-1')
        try:
            await save_prediction(db, exact.id, 7, '0-0', editing=False)
        except ValueError:
            pass
        else:
            raise AssertionError('A second submission overwrote the registered score')
        await save_prediction(db, exact.id, 7, '2-1', editing=True, previous_choice='2-1')
        await save_prediction(db, exact.id, 8, '3-1')
        await withdraw_prediction(db, exact.id, 8)
        assert await db.scalar(select(FootballPrediction.id).where(
            FootballPrediction.match_id == exact.id, FootballPrediction.user_id == 8)) is None
        await save_prediction(db, exact.id, 8, '3-1', editing=False)
        exact.entries_closed = True
        await db.flush()
        try:
            await save_prediction(db, exact.id, 7, '0-0', editing=True)
        except ValueError:
            pass
        else:
            raise AssertionError('Manual closure allowed an edit')
        exact.starts_at = datetime.now(UTC)-timedelta(hours=2)
        await db.commit()
        await settle_match(db, exact.id, 2, 1)
        await db.commit()
        winners = (await db.scalars(select(FootballPrediction.user_id).where(
            FootballPrediction.match_id == exact.id, FootballPrediction.is_winner))).all()
        assert winners == [7]
        removed = FootballMatch(home_team='E', away_team='F', starts_at=datetime.now(UTC)+timedelta(hours=1),
                                status='open', prize_type='days', prize_value=1, max_winners=1)
        db.add(removed)
        await db.flush()
        await save_prediction(db, removed.id, 8, 'draw')
        viewer = SimpleNamespace(id=8)
        assert [m['id'] for m in await list_matches(viewer, db, match_id=removed.id)] == [removed.id]
        assert removed.id in [m['id'] for m in await list_matches(viewer, db)]
        await delete_match(removed.id, viewer, db)
        assert removed.status == 'void' and removed.archived
        assert removed.id not in [m['id'] for m in await list_matches(viewer, db)]
        assert await db.scalar(select(FootballPrediction.id).where(FootballPrediction.match_id == removed.id))
    await engine.dispose()

asyncio.run(main())
'''
    result = subprocess.run([sys.executable, '-X', 'utf8', '-c', code], capture_output=True, encoding='utf-8', timeout=60)
    assert result.returncode == 0, result.stderr
