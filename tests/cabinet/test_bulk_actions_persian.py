"""Persian messages for bulk actions, including exact balance amounts."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.cabinet.routes import admin_bulk_actions as bulk


@pytest.mark.asyncio
@pytest.mark.parametrize(('amount', 'shown'), [(200000, '2,000 تومان'), (200050, '2,000.5 تومان')])
@pytest.mark.parametrize('dry_run', [True, False])
async def test_bulk_balance_uses_exact_toman(monkeypatch, amount, shown, dry_run):
    credit = AsyncMock(return_value=True)
    monkeypatch.setattr(bulk, 'add_user_balance', credit)
    user = SimpleNamespace(id=7, username='operator')
    params = SimpleNamespace(amount_kopeks=amount, balance_description='متن دلخواه')
    result = await bulk._do_add_balance(AsyncMock(), user, params, dry_run)
    assert result.success and shown in result.message and '₽' not in result.message
    assert credit.await_count == int(not dry_run)
    if not dry_run:
        assert credit.await_args.kwargs['amount_kopeks'] == amount


@pytest.mark.parametrize(('func', 'name'), [
    (bulk._require_days, 'روز'), (bulk._require_tariff_id, 'طرح'),
    (bulk._require_traffic_gb, 'ترافیک'), (bulk._require_amount_kopeks, 'مبلغ'),
    (bulk._require_device_limit, 'دستگاه'),
])
def test_bulk_validation_is_persian(func, name):
    params = SimpleNamespace(days=None, tariff_id=None, traffic_gb=None, amount_kopeks=None, device_limit=None)
    with pytest.raises(HTTPException) as exc:
        func(params)
    assert name in exc.value.detail


def test_recurring_conflict_does_not_expose_raw_error():
    assert 'CisPay' in bulk._recurring_guard_message(ValueError('Сначала отключите автоплатёж CisPay'))
    assert 'HOT Pay' in bulk._recurring_guard_message(ValueError('Сначала отключите автоплатёж HOT Pay'))
    assert 'secret' not in bulk._recurring_guard_message(ValueError('secret'))


@pytest.mark.asyncio
async def test_missing_user_is_counted_as_skipped_in_json_and_stream(monkeypatch):
    import json
    from app.cabinet.schemas.bulk_actions import BulkActionParams, BulkActionType, BulkExecuteRequest

    monkeypatch.setattr(bulk, 'get_user_by_id', AsyncMock(return_value=None))
    request = BulkExecuteRequest(action=BulkActionType.ADD_BALANCE, user_ids=[5],
                                 params=BulkActionParams(amount_kopeks=100), dry_run=True)
    response = await bulk.bulk_execute(request, stream=False, admin=SimpleNamespace(id=1), db=AsyncMock())
    assert response.skipped_count == 1 and response.error_count == 0
    assert 'پیدا نشد' in response.results[0].message
    response_stream = await bulk.bulk_execute(request, stream=True, admin=SimpleNamespace(id=1), db=AsyncMock())
    events = [json.loads(chunk.removeprefix('data: ').strip()) async for chunk in response_stream.body_iterator]
    assert events[-1]['skipped_count'] == 1 and events[-1]['error_count'] == 0
    assert 'پیدا نشد' in events[0]['message']
