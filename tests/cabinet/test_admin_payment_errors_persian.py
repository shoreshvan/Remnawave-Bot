from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.cabinet.routes import admin_payments
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize('endpoint', [admin_payments.search_payments_endpoint, admin_payments.search_payments_stats_endpoint])
async def test_invalid_date_range_is_persian(persian, endpoint):
    now = datetime.now(UTC)
    kwargs = dict(search=None, status_filter='all', method_filter=None, period='24h',
                  date_from=now, date_to=now - timedelta(days=1),
                  admin=SimpleNamespace(language='fa'), db=AsyncMock())
    if endpoint is admin_payments.search_payments_endpoint:
        kwargs.update(page=1, per_page=20)
    with pytest.raises(HTTPException) as exc:
        await endpoint(**kwargs)
    assert exc.value.status_code == 400
    assert exc.value.detail == persian.t('CABINET_ADMIN_PAYMENTS_DATE_FROM_AFTER_TO')


@pytest.mark.asyncio
@pytest.mark.parametrize('endpoint', [admin_payments.get_pending_payment_details, admin_payments.check_payment_status])
async def test_invalid_payment_method_is_persian(persian, endpoint):
    with pytest.raises(HTTPException) as exc:
        await endpoint('invalid-method', 1, 'provider', SimpleNamespace(language=None), AsyncMock())
    assert exc.value.status_code == 400
    assert exc.value.detail == persian.t('CABINET_ADMIN_PAYMENTS_INVALID_METHOD')


@pytest.mark.asyncio
@pytest.mark.parametrize('endpoint', [admin_payments.get_pending_payment_details, admin_payments.check_payment_status])
async def test_missing_payment_is_persian(persian, monkeypatch, endpoint):
    monkeypatch.setattr(admin_payments, 'get_payment_record', AsyncMock(return_value=None))
    method = next(iter(admin_payments.PaymentMethod)).value
    with pytest.raises(HTTPException) as exc:
        await endpoint(method, 1, 'provider', SimpleNamespace(language='fa'), AsyncMock())
    assert exc.value.status_code == 404
    assert exc.value.detail == persian.t('CABINET_ADMIN_PAYMENTS_NOT_FOUND')


@pytest.mark.parametrize(('status', 'key'), [
    ('new', 'ADMIN_PAYMENT_STATUS_PENDING'),
    ('process', 'ADMIN_PAYMENT_STATUS_PROCESSING'),
    ('fail', 'ADMIN_PAYMENT_STATUS_FAILED'),
    ('canceled', 'ADMIN_PAYMENT_STATUS_CANCELED'),
    ('unknown', 'ADMIN_PAYMENT_STATUS_UNKNOWN'),
])
def test_payment_status_is_persian(persian, status, key):
    record = SimpleNamespace(method=admin_payments.PaymentMethod.PAL24, status=status,
                             is_paid=False, payment=SimpleNamespace())
    assert admin_payments._get_status_info(record, 'fa')[1] == persian.t(key)


@pytest.mark.parametrize(('payload', 'expected'), [
    ({'operation': {'code': 'E42', 'message': 'Provider failure'}}, 'پرداخت رد شد؛ کد درگاه: E42'),
    ({'decline_message': 'Provider failure'}, 'پرداخت توسط درگاه رد شد؛ جزئیات بیشتری در دسترس نیست.'),
])
def test_decline_reason_hides_foreign_provider_prose(persian, payload, expected):
    record = SimpleNamespace(status='failed', payment=SimpleNamespace(callback_payload=payload))
    assert admin_payments._extract_decline_reason(record, 'fa') == expected


@pytest.mark.parametrize(('method', 'status', 'key'), [
    ('ATLASPAY', 'underpaid_review', 'CABINET_PAYMENT_STATUS_UNDERPAID_REVIEW'),
    ('HOOSHPAY', 'pending', 'ADMIN_PAYMENT_STATUS_PENDING'),
    ('TONPAYS', 'need_action', 'CABINET_PAYMENT_STATUS_ACTION_REQUIRED'),
    ('NOWPAYMENTS', 'processing', 'CABINET_PAYMENT_STATUS_NETWORK_CONFIRMING'),
])
def test_selected_gateway_status_is_persian(persian, method, status, key):
    record = SimpleNamespace(method=getattr(admin_payments.PaymentMethod, method), status=status,
                             is_paid=False, payment=SimpleNamespace())
    assert admin_payments._get_status_info(record, 'fa')[1] == persian.t(key)


def test_admin_payment_api_documentation_is_persian():
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(admin_payments.router)
    spec = app.openapi()
    operation = spec['paths']['/admin/payments/search']['get']
    assert operation['summary'] == 'جست‌وجوی پرداخت‌ها'
    assert operation['description'] == 'جست‌وجوی پرداخت‌ها با فیلتر وضعیت، روش و بازه زمانی.'
    assert next(p for p in operation['parameters'] if p['name'] == 'date_from')['description'].startswith('شروع')
    assert spec['components']['schemas']['PendingPaymentResponse']['description'] == 'جزئیات پرداخت در انتظار.'
