from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.cabinet.routes import balance
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.asyncio
async def test_missing_balance_user_error_is_persian(persian, monkeypatch):
    monkeypatch.setattr(balance, 'get_user_by_id', AsyncMock(return_value=None))
    with pytest.raises(HTTPException) as exc:
        await balance.get_balance(user=SimpleNamespace(id=1, language=None), db=AsyncMock())
    assert exc.value.status_code == 404
    assert exc.value.detail == persian.t('CABINET_BALANCE_USER_NOT_FOUND')


@pytest.mark.asyncio
@pytest.mark.parametrize(('amount', 'minimum', 'maximum', 'expected'), [
    (100, 200000, 400000, '2٬000 تومان'),
    (500000, 100, 400025, '4٬000.25 تومان'),
])
async def test_persian_topup_limits_show_exact_toman(persian, monkeypatch, amount, minimum, maximum, expected):
    method = SimpleNamespace(id='atlaspay', is_available=True, min_amount_kopeks=minimum, max_amount_kopeks=maximum)
    monkeypatch.setattr(balance, 'get_payment_methods', AsyncMock(return_value=[method]))
    request = SimpleNamespace(payment_method='atlaspay', amount_kopeks=amount)
    with pytest.raises(HTTPException) as exc:
        await balance.create_topup(request, user=SimpleNamespace(language='fa'), db=AsyncMock())
    assert expected in exc.value.detail
    assert '.00' not in exc.value.detail and '₽' not in exc.value.detail
