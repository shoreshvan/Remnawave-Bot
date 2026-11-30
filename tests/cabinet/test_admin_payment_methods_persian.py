from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.cabinet.routes import admin_payment_methods as routes
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.parametrize(('amounts', 'fragment'), [
    ([0], 'بیشتر از صفر'),
    ([routes.MAX_QUICK_AMOUNT_KOPEKS + 1], 'تومان'),
    (list(range(1, routes.MAX_QUICK_AMOUNTS + 2)), 'حداکثر'),
])
def test_quick_amount_validation_is_persian(persian, amounts, fragment):
    with pytest.raises(ValidationError) as exc:
        routes.PaymentMethodConfigUpdateRequest(quick_amounts=amounts)
    message = exc.value.errors()[0]['msg']
    assert fragment in message and 'rub' not in message and '₽' not in message


@pytest.mark.asyncio
async def test_missing_payment_method_is_persian(persian, monkeypatch):
    monkeypatch.setattr(routes, 'get_config_by_method_id', AsyncMock(return_value=None))
    with pytest.raises(HTTPException) as exc:
        await routes.get_payment_method('atlaspay', admin=SimpleNamespace(language='fa'), db=AsyncMock())
    assert 'روش پرداخت' in exc.value.detail and 'atlaspay' in exc.value.detail


@pytest.mark.asyncio
async def test_unknown_payment_error_does_not_expose_raw_details(persian, monkeypatch):
    monkeypatch.setattr(routes, 'update_config', AsyncMock(side_effect=ValueError('private provider error')))
    with pytest.raises(HTTPException) as exc:
        await routes.update_payment_method('hooshpay', routes.PaymentMethodConfigUpdateRequest(),
                                           admin=SimpleNamespace(id=1, language='fa'), db=AsyncMock())
    assert exc.value.status_code == 422
    assert exc.value.detail == persian.t('PAYMENT_CONFIG_INVALID')


@pytest.mark.parametrize('method', ['atlaspay', 'hooshpay', 'tonpays', 'nowpayments'])
def test_selected_provider_default_names_and_operator_override_are_preserved(method, monkeypatch):
    configured = {'atlaspay': 'اطلس‌پی', 'hooshpay': 'هوش‌پی', 'tonpays': 'تون‌پی', 'nowpayments': 'NOWPayments'}
    monkeypatch.setattr(routes.settings, f'{method.upper()}_DISPLAY_NAME', configured[method])
    defaults = routes._get_method_defaults(include_disabled_sub_options=True)
    config = SimpleNamespace(method_id=method, sort_order=0, is_enabled=True, display_name='نام دلخواه',
                             description=None, sub_options=None, quick_amounts=None, min_amount_kopeks=None,
                             max_amount_kopeks=None, user_type_filter='all', first_topup_filter='any',
                             promo_group_filter_mode='all', allowed_promo_groups=[], open_url_direct=False,
                             created_at=None, updated_at=None)
    result = routes._enrich_config(config, defaults)
    assert result.default_display_name == configured[method]
    assert result.display_name == 'نام دلخواه'
    assert result.available_sub_options is None
