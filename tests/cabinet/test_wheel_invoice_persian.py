from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.cabinet.routes import wheel
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize(('enabled', 'stars_enabled', 'key'), [
    (False, False, 'CABINET_WHEEL_UNAVAILABLE'),
    (True, False, 'CABINET_WHEEL_STARS_PAYMENT_DISABLED'),
])
async def test_wheel_invoice_unavailable_is_persian(persian, monkeypatch, enabled, stars_enabled, key):
    config = SimpleNamespace(is_enabled=enabled, spin_cost_stars_enabled=stars_enabled, spin_cost_stars=0)
    monkeypatch.setattr(wheel, 'get_or_create_wheel_config', AsyncMock(return_value=config))
    with pytest.raises(HTTPException) as exc:
        await wheel.create_stars_invoice(SimpleNamespace(language=None), AsyncMock())
    assert exc.value.status_code == 400
    assert exc.value.detail == persian.t(key)


@pytest.mark.parametrize(('reason', 'key'), [
    ('wheel_disabled', 'WHEEL_AVAILABILITY_WHEEL_DISABLED'),
    ('daily_limit_reached', 'WHEEL_AVAILABILITY_DAILY_LIMIT_REACHED'),
    ('no_payment_method_available', 'WHEEL_AVAILABILITY_NO_PAYMENT_METHOD_AVAILABLE'),
    ('no_prizes_configured', 'WHEEL_AVAILABILITY_NO_PRIZES_CONFIGURED'),
    ('insufficient_balance', 'WHEEL_AVAILABILITY_INSUFFICIENT_BALANCE'),
    ('unexpected', 'WHEEL_AVAILABILITY_UNKNOWN'),
])
def test_wheel_availability_message_is_persian(persian, reason, key):
    assert wheel.wheel_service._get_error_message(reason, 'fa') == persian.t(key)


def test_wheel_api_documentation_is_persian():
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(wheel.router)
    spec = app.openapi()
    operation = spec['paths']['/wheel/stars-invoice']['post']
    assert operation['summary'] == 'ساخت فاکتور Stars'
    assert spec['components']['schemas']['StarsInvoiceResponse']['description'] == 'لینک فاکتور Stars و مبلغ پرداخت.'
