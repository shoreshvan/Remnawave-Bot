"""Row-lock and deadline checks that require a real PostgreSQL server."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.database.models import FootballMatch, FootballPrediction, User
from app.services.football_predictions import save_prediction, settle_match
from tests.fixtures.postgres_db import lock_waiter_appeared, postgres_sessions


pytestmark = pytest.mark.postgres


async def test_new_member_exact_score_gift_retries_without_second_subscription(postgres_database, monkeypatch):
    from unittest.mock import AsyncMock
    from types import SimpleNamespace
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from app.database.models import Subscription, Tariff
    from app.services.football_predictions import process_pending_rewards, process_football_notifications
    from app.services.subscription_service import SubscriptionService
    from tests.fixtures.postgres_db import postgres_engine

    tables = [FootballPrediction.__table__, FootballMatch.__table__, User.__table__, Tariff.__table__]
    async with postgres_engine(postgres_database, tables) as engine:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as db:
            db.add(User(id=1, telegram_id=1234))
            tariff = Tariff(name='gift', traffic_limit_gb=10, device_limit=2)
            db.add(tariff)
            await db.flush()
            match = FootballMatch(home_team='A', away_team='B', starts_at=datetime.now(UTC)+timedelta(days=1),
                                  status='open', prediction_mode='exact', prize_type='subscription',
                                  gift_tariff_id=tariff.id, prize_value=7, max_winners=1)
            db.add(match)
            await db.flush()
            await save_prediction(db, match.id, 1, '۲-۱')
            match.starts_at = datetime.now(UTC)-timedelta(hours=2)
            await db.flush()
            await settle_match(db, match.id, 2, 1)
            await db.commit()
        calls = []

        async def panel_create(self, db, sub):
            calls.append(sub.id)
            if len(calls) == 1:
                return None
            sub.subscription_url = 'https://example.invalid/test-subscription'
            await db.commit()
            return object()

        monkeypatch.setattr(SubscriptionService, 'create_remnawave_user', panel_create)
        for _ in range(3):
            await process_pending_rewards(factory)
        async with factory() as db:
            sub = (await db.scalars(select(Subscription))).one()
            prize = (await db.scalars(select(FootballPrediction))).one()
            assert calls == [sub.id, sub.id]
            assert prize.reward_status == 'delivered' and prize.reward_subscription_id == sub.id
            assert sub.traffic_limit_gb == 10 and not sub.autopay_enabled
        bot = SimpleNamespace(send_message=AsyncMock())
        for _ in range(3):
            await process_football_notifications(factory, bot)
        assert bot.send_message.await_count == 2
        assert bot.send_message.await_args.args[0] == 1234
        assert sub.subscription_url in bot.send_message.await_args.args[1]


async def test_subscription_prize_waits_and_starts_full_term(postgres_database):
    from app.database.models import Subscription, Tariff
    from app.services.football_predictions import apply_subscription_reward
    tables = [FootballPrediction.__table__, FootballMatch.__table__, User.__table__, Tariff.__table__]
    async with postgres_sessions(postgres_database, tables) as (db, _):
        now = datetime.now(UTC)
        db.add(User(id=1))
        tariff = Tariff(name='football', traffic_limit_gb=10, device_limit=2)
        db.add(tariff)
        await db.flush()
        current = Subscription(user_id=1, status='active', end_date=now + timedelta(days=2))
        match = FootballMatch(home_team='A', away_team='B', starts_at=now, status='drawn',
                              prize_type='subscription', gift_tariff_id=tariff.id, prize_value=7, max_winners=1)
        db.add_all([current, match])
        await db.flush()
        prize = FootballPrediction(match_id=match.id, user_id=1, choice='home', is_winner=True, reward_status='pending')
        db.add(prize)
        await db.commit()
        assert await apply_subscription_reward(db, prize.id) is None
        assert prize.reward_status == 'pending' and current.end_date == now + timedelta(days=2)
        current.status = 'expired'
        current.is_trial = False
        current.end_date = now - timedelta(minutes=1)
        await db.commit()
        target = await apply_subscription_reward(db, prize.id)
        await db.commit()
        sub = await db.get(Subscription, target)
        assert sub.end_date >= now + timedelta(days=7)
        assert sub.traffic_limit_gb == 10 and not sub.autopay_enabled
        assert await apply_subscription_reward(db, prize.id) is None


@pytest.mark.asyncio
async def test_prediction_waiting_on_lock_rechecks_deadline(postgres_database):
    tables = [FootballPrediction.__table__, FootballMatch.__table__, User.__table__]
    async with postgres_sessions(postgres_database, tables, count=3) as (owner, waiter, observer):
        owner.add(User(id=1))
        match = FootballMatch(home_team='A', away_team='B', starts_at=datetime.now(UTC) + timedelta(hours=1),
                              status='open', prize_type='days', prize_value=1, max_winners=1)
        owner.add(match)
        await owner.commit()
        match_id = match.id
        locked = await owner.scalar(select(FootballMatch).where(FootballMatch.id == match_id).with_for_update())
        task = asyncio.create_task(save_prediction(waiter, match_id, 1, 'home'))
        try:
            assert await lock_waiter_appeared(observer)
            locked.starts_at = datetime.now(UTC) + timedelta(minutes=5)
            await owner.commit()
            with pytest.raises(ValueError, match='closed'):
                await asyncio.wait_for(task, timeout=5)
            await waiter.rollback()
            assert await observer.scalar(select(FootballPrediction.id)) is None
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_concurrent_result_submission_draws_once(postgres_database):
    tables = [FootballPrediction.__table__, FootballMatch.__table__, User.__table__]
    async with postgres_sessions(postgres_database, tables, count=3) as (first, second, observer):
        first.add_all([User(id=1), User(id=2)])
        match = FootballMatch(home_team='A', away_team='B', starts_at=datetime.now(UTC) - timedelta(hours=2),
                              status='open', prize_type='days', prize_value=1, max_winners=1)
        first.add(match)
        await first.flush()
        first.add_all([FootballPrediction(match_id=match.id, user_id=i, choice='home') for i in (1, 2)])
        await first.commit()
        match_id = match.id
        await settle_match(first, match_id, 2, 0)
        task = asyncio.create_task(settle_match(second, match_id, 2, 0))
        try:
            assert await lock_waiter_appeared(observer)
            await first.commit()
            await asyncio.wait_for(task, timeout=5)
            await second.commit()
            winners = (await observer.scalars(select(FootballPrediction).where(FootballPrediction.is_winner))).all()
            assert len(winners) == 1 and winners[0].reward_status == 'pending'
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
