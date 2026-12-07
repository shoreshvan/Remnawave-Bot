from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database.models import PaymentMethod, TransactionType, WalletBonusCampaign
from app.services import wallet_bonus


@pytest.mark.asyncio
@pytest.mark.parametrize(('gateway', 'amount', 'seconds', 'expected'), [
    ('atlaspay', 20_000_100, 0, 4_000_000),
    ('hooshpay', 20_000_499, 59, 4_000_000),
    ('nowpayments', 20_000_000, 30, 4_000_000),
    ('nowpayments', 19_999_900, 30, 0),
    ('tonpays', 20_000_000, 60, 0),
    ('tonpays', 20_000_000, -1, 0),
    ('cryptobot', 20_000_000, 30, 0),
])
async def test_wallet_bonus_boundaries(monkeypatch, gateway, amount, seconds, expected):
    start = datetime(2026, 12, 6, tzinfo=UTC)
    engine = create_engine('sqlite://')
    WalletBonusCampaign.__table__.create(engine)
    with Session(engine) as session:
        session.add(WalletBonusCampaign(name='هدیه زمستان', starts_at=start, ends_at=start + timedelta(minutes=1),
                                        minimum_kopeks=20_000_000, percent=20, gateways=list(wallet_bonus.GATEWAYS)))
        session.commit()
        db = SimpleNamespace(scalar=AsyncMock(side_effect=session.scalar))
        ledger = AsyncMock()
        monkeypatch.setattr(wallet_bonus, 'create_transaction', ledger)
        user = SimpleNamespace(id=1, balance_kopeks=100)
        reward = await wallet_bonus.apply_wallet_bonus(
            db, user=user, deposit=SimpleNamespace(id=42), method=PaymentMethod(gateway),
            paid_at=start + timedelta(seconds=seconds), amount_kopeks=amount,
        )
        assert reward == expected
        assert user.balance_kopeks == 100 + expected
        if expected:
            row = ledger.await_args.kwargs
            assert 'هدیه زمستان' in row['description']
            assert (row['type'], row['amount_kopeks'], row['external_id'], row['commit']) == (
                TransactionType.TOPUP_BONUS, expected, 'wallet-bonus:42', False,
            )
        else:
            ledger.assert_not_awaited()


@pytest.mark.asyncio
async def test_admin_can_schedule_selected_gateways_and_overlap_is_rejected():
    from app.handlers.admin import wallet_bonus as admin
    from unittest.mock import MagicMock

    start = datetime.now(UTC) + timedelta(days=3)
    ends = start + timedelta(days=1)
    data = {}
    state = AsyncMock()
    state.update_data.side_effect = lambda **values: data.update(values)
    state.get_data.side_effect = lambda: data.copy()
    message = SimpleNamespace(answer=AsyncMock())
    for step, value in (
        (admin.name_step, 'هدیه <ویژه>'), (admin.start_step, admin.local_time(start)),
        (admin.end_step, admin.local_time(ends)), (admin.minimum_step, '۱۰۰٬۰۰۰'), (admin.percent_step, '۲۰'),
    ):
        message.text = value
        await step.__wrapped__(message, state)
    callback = SimpleNamespace(message=AsyncMock(), answer=AsyncMock(), data='wallet_bonus_pick_tonpays')
    await admin.pick.__wrapped__(callback, state)
    await admin.review.__wrapped__(callback, state)
    assert 'هدیه &lt;ویژه&gt;' in callback.message.edit_text.await_args.args[0]
    engine = create_engine('sqlite://')
    WalletBonusCampaign.__table__.create(engine)
    with Session(engine) as session:
        db = MagicMock(wraps=session)
        for name in ('execute', 'scalar', 'commit', 'rollback', 'refresh'):
            setattr(db, name, AsyncMock(side_effect=getattr(session, name)))
        await admin.save.__wrapped__(callback, db, state)
        campaign = session.query(WalletBonusCampaign).one()
        assert campaign.name == 'هدیه <ویژه>'
        assert campaign.minimum_kopeks == 10_000_000
        assert campaign.percent == 20
        assert set(campaign.gateways) == {'atlaspay', 'nowpayments', 'hooshpay'}
        await admin.save.__wrapped__(callback, db, state)
        db.rollback.assert_awaited_once()
        assert session.query(WalletBonusCampaign).count() == 1


@pytest.mark.asyncio
async def test_edit_then_delete_preserves_past_payment_terms():
    from unittest.mock import MagicMock

    now = datetime.now(UTC)
    engine = create_engine('sqlite://')
    WalletBonusCampaign.__table__.create(engine)
    with Session(engine) as session:
        db = MagicMock(wraps=session)
        for name in ('execute', 'scalar', 'commit', 'rollback', 'refresh', 'get', 'delete'):
            setattr(db, name, AsyncMock(side_effect=getattr(session, name)))
        terms = dict(name='اول', starts_at=now - timedelta(hours=1), ends_at=now + timedelta(days=1),
                     minimum_toman=1000, percent=10, gateways=['atlaspay'])
        first = await wallet_bonus.create_wallet_campaign(db, **terms)
        original_start = first.starts_at
        edited = await wallet_bonus.create_wallet_campaign(db, **(terms | {'percent': 20}), campaign_id=first.id)
        assert (await wallet_bonus.active_wallet_campaign(db, original_start)).percent == 10
        assert (await wallet_bonus.active_wallet_campaign(db, edited.starts_at)).percent == 20
        await wallet_bonus.delete_wallet_campaign(db, edited.id)
        assert await wallet_bonus.active_wallet_campaign(db, datetime.now(UTC)) is None
        assert (await wallet_bonus.active_wallet_campaign(db, original_start)).percent == 10
        future = await wallet_bonus.create_wallet_campaign(db, **(terms | {'starts_at': now + timedelta(hours=1)}))
        await wallet_bonus.delete_wallet_campaign(db, future.id)
        assert session.get(WalletBonusCampaign, future.id) is None
