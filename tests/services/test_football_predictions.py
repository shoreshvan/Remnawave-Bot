from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services.football_predictions import MatchOutcome, apply_days_reward, apply_traffic_reward, can_predict, choose_winners, match_outcome, process_football_notifications, save_prediction, settle_match, sync_applied_reward


def test_prediction_closes_exactly_five_minutes_before_kickoff():
    kickoff = datetime(2026, 12, 12, 20, tzinfo=UTC)
    deadline = kickoff - timedelta(minutes=5)
    assert can_predict(kickoff, deadline - timedelta(microseconds=1))
    assert not can_predict(kickoff, deadline)
    assert not can_predict(kickoff, kickoff)


def test_naive_times_are_rejected():
    with pytest.raises(ValueError):
        can_predict(datetime(2026, 12, 12), datetime.now(UTC))


@pytest.mark.parametrize(('home', 'away', 'expected'), [(2, 1, MatchOutcome.HOME), (0, 0, MatchOutcome.DRAW), (1, 3, MatchOutcome.AWAY)])
def test_result(home, away, expected):
    assert match_outcome(home, away) == expected


@pytest.mark.parametrize(('home', 'away'), [(-1, 0), (0, -1), (True, 1), (1.5, 0)])
def test_invalid_scores(home, away):
    with pytest.raises(ValueError):
        match_outcome(home, away)


def test_draw_selects_unique_eligible_users_and_handles_small_pools():
    assert set(choose_winners([1, 2], 5)) == {1, 2}
    assert choose_winners([], 1) == []
    assert len(set(choose_winners(range(100), 10))) == 10
    with pytest.raises(ValueError):
        choose_winners([1, 1], 1)
    with pytest.raises(ValueError):
        choose_winners([1], 0)


@pytest.mark.asyncio
async def test_existing_prediction_can_be_changed_before_lock():
    now = datetime.now(UTC)
    match = SimpleNamespace(status='open', starts_at=now + timedelta(minutes=10))
    prediction = SimpleNamespace(choice='home')
    db = MagicMock()
    db.get_bind.return_value.dialect.name = 'postgresql'
    db.scalar = AsyncMock(side_effect=[match, now, prediction])
    db.flush = AsyncMock()
    result = await save_prediction(db, 1, 2, 'away')
    assert result.choice == 'away'
    db.flush.assert_awaited_once()


@pytest.mark.asyncio
async def test_prediction_at_deadline_is_rejected_after_lock():
    now = datetime.now(UTC)
    match = SimpleNamespace(status='open', starts_at=now + timedelta(minutes=5))
    db = MagicMock()
    db.get_bind.return_value.dialect.name = 'postgresql'
    db.scalar = AsyncMock(side_effect=[match, now])
    db.flush = AsyncMock()
    with pytest.raises(ValueError, match='closed'):
        await save_prediction(db, 1, 2, 'home')
    db.flush.assert_not_awaited()


@pytest.mark.asyncio
async def test_settlement_records_winners_once():
    now = datetime.now(UTC)
    match = SimpleNamespace(status='open', starts_at=now - timedelta(hours=2), max_winners=5)
    predictions = [SimpleNamespace(user_id=1), SimpleNamespace(user_id=2)]
    db = MagicMock()
    db.get_bind.return_value.dialect.name = 'postgresql'
    db.scalar = AsyncMock(side_effect=[match, now])
    result = MagicMock()
    result.all.return_value = predictions
    db.scalars = AsyncMock(return_value=result)
    db.flush = AsyncMock()
    await settle_match(db, 3, 2, 1)
    assert match.status == 'drawn'
    assert (match.home_goals, match.away_goals) == (2, 1)
    assert all(p.is_winner and p.reward_status == 'pending' for p in predictions)
    db.scalar = AsyncMock(return_value=match)
    db.scalars.reset_mock()
    await settle_match(db, 3, 2, 1)
    db.scalars.assert_not_awaited()
    with pytest.raises(ValueError, match='already recorded'):
        await settle_match(db, 3, 0, 0)


@pytest.mark.asyncio
async def test_applied_day_prize_is_not_applied_twice(monkeypatch):
    extend = AsyncMock()
    monkeypatch.setattr('app.database.crud.subscription.extend_subscription', extend)
    prediction = SimpleNamespace(user_id=4, is_winner=True, reward_status='applied', reward_subscription_id=9)
    db = MagicMock()
    db.get = AsyncMock(return_value=prediction)
    db.execute = AsyncMock()
    db.scalar = AsyncMock(return_value=prediction)
    assert await apply_days_reward(db, 1) == 9
    extend.assert_not_awaited()


@pytest.mark.asyncio
async def test_pending_day_prize_without_subscription_remains_pending(monkeypatch):
    monkeypatch.setattr('app.database.crud.subscription.get_active_subscriptions_by_user_id', AsyncMock(return_value=[]))
    prediction = SimpleNamespace(user_id=4, match_id=3, is_winner=True, reward_status='pending')
    match = SimpleNamespace(status='drawn', prize_type='days')
    db = MagicMock()
    db.get = AsyncMock(side_effect=[prediction, match])
    db.execute = AsyncMock()
    db.scalar = AsyncMock(return_value=prediction)
    with pytest.raises(ValueError, match='No eligible'):
        await apply_days_reward(db, 1)
    assert prediction.reward_status == 'pending'


@pytest.mark.asyncio
async def test_day_prize_records_target_in_same_transaction(monkeypatch):
    target = SimpleNamespace(id=9, user_id=4, tariff=None, days_left=30)
    extend = AsyncMock()
    monkeypatch.setattr('app.database.crud.subscription.extend_subscription', extend)
    monkeypatch.setattr('app.database.crud.subscription.get_active_subscriptions_by_user_id', AsyncMock(return_value=[target]))
    prediction = SimpleNamespace(user_id=4, match_id=3, is_winner=True, reward_status='pending')
    match = SimpleNamespace(status='drawn', prize_type='days', prize_value=3)
    db = MagicMock()
    db.get = AsyncMock(side_effect=[prediction, match])
    db.execute = AsyncMock()
    db.scalar = AsyncMock(return_value=prediction)
    db.flush = AsyncMock()
    assert await apply_days_reward(db, 1) == 9
    extend.assert_awaited_once_with(db, target, 3, commit=False, convert_trial=False,
                                    deactivate_other_trials=False, reset_used_traffic=False)
    assert (prediction.reward_subscription_id, prediction.reward_status) == (9, 'applied')
    db.commit.assert_not_called()


@pytest.mark.asyncio
async def test_failed_panel_sync_leaves_prize_applied(monkeypatch):
    prediction = SimpleNamespace(match_id=3, is_winner=True, reward_status='applied', reward_subscription_id=9, user_id=4)
    db = AsyncMock()
    db.get.side_effect = [prediction, SimpleNamespace(prize_type='days')]
    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=db)
    session.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr('app.database.crud.subscription.get_subscription_by_id_for_user', AsyncMock(return_value=object()))
    panel = MagicMock()
    panel.update_remnawave_user = AsyncMock(return_value=None)
    monkeypatch.setattr('app.services.subscription_service.SubscriptionService', lambda: panel)
    assert not await sync_applied_reward(lambda: session, 1)
    assert prediction.reward_status == 'applied'
    db.rollback.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['subscription', 'days', 'traffic'])
async def test_successful_panel_sync_marks_delivery(monkeypatch, kind):
    prediction = SimpleNamespace(match_id=3, is_winner=True, reward_status='applied', reward_subscription_id=9, user_id=4)
    db = AsyncMock()
    db.get.side_effect = [prediction, SimpleNamespace(prize_type=kind)]
    db.scalar.return_value = prediction
    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=db)
    session.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr('app.database.crud.subscription.get_subscription_by_id_for_user', AsyncMock(return_value=object()))
    panel = MagicMock()
    panel.update_remnawave_user = AsyncMock(return_value=object())
    panel.create_remnawave_user = AsyncMock(return_value=object())
    monkeypatch.setattr('app.services.subscription_service.SubscriptionService', lambda: panel)
    assert await sync_applied_reward(lambda: session, 1)
    assert prediction.reward_status == 'delivered'
    assert panel.create_remnawave_user.await_count == int(kind == 'subscription')
    assert panel.update_remnawave_user.await_count == int(kind != 'subscription')
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_traffic_reward_needs_finite_subscription(monkeypatch):
    monkeypatch.setattr('app.database.crud.subscription.get_active_subscriptions_by_user_id', AsyncMock(return_value=[]))
    prediction = SimpleNamespace(user_id=4, match_id=3, is_winner=True, reward_status='pending')
    match = SimpleNamespace(status='drawn', prize_type='traffic')
    db = MagicMock()
    db.get = AsyncMock(side_effect=[prediction, match])
    with pytest.raises(ValueError, match='limited-traffic'):
        await apply_traffic_reward(db, 1)
    assert prediction.reward_status == 'pending'


@pytest.mark.asyncio
async def test_completed_traffic_reward_is_not_reapplied(monkeypatch):
    apply = AsyncMock()
    monkeypatch.setattr('app.services.traffic_purchase_service.add_subscription_traffic', apply)
    prediction = SimpleNamespace(is_winner=True, reward_status='delivered', reward_subscription_id=9)
    db = MagicMock()
    db.get = AsyncMock(return_value=prediction)
    assert await apply_traffic_reward(db, 1) == 9
    apply.assert_not_awaited()


@pytest.mark.asyncio
async def test_notification_records_success_after_send():
    prediction = SimpleNamespace(match_id=1, user_id=2, is_winner=True, reward_status='pending',
                                 result_notified_at=None, reward_notified_at=None)
    match = SimpleNamespace(status='drawn', home_team='<A>', away_team='B', home_goals=2, away_goals=0,
                            prize_type='subscription', prize_value=7)
    user = SimpleNamespace(telegram_id=123)
    ids1, ids2 = MagicMock(), MagicMock()
    ids1.all.return_value = [1]
    ids2.all.return_value = []
    db = AsyncMock()
    db.scalars.side_effect = [ids1, ids2]
    db.scalar.return_value = prediction
    db.get.side_effect = [match, user]
    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=db)
    session.__aexit__ = AsyncMock(return_value=False)
    bot = SimpleNamespace(send_message=AsyncMock())
    await process_football_notifications(lambda: session, bot)
    assert prediction.result_notified_at is not None
    assert 'پس از پایان' in bot.send_message.await_args.args[1]
    assert '&lt;A&gt;' in bot.send_message.await_args.args[1]
    db.commit.assert_awaited_once()
