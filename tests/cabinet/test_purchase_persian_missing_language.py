from types import SimpleNamespace

import pytest

from app.services.subscription_purchase_service import PurchaseValidationError, purchase_service
from tests.fixtures.persian import persian  # noqa: F401


def test_purchase_invalid_period_defaults_to_persian(persian):
    context = SimpleNamespace(user=SimpleNamespace(language=None), period_map={})
    with pytest.raises(PurchaseValidationError) as error:
        purchase_service.parse_selection(context, {'period_id': 'invalid'})
    assert str(error.value) == persian.t('PURCHASE_SELECT_PERIOD')
    assert error.value.code == 'invalid_period'


def test_purchase_preview_shows_exact_toman(persian):
    context = SimpleNamespace(user=SimpleNamespace(language=None), balance_kopeks=200000)
    pricing = SimpleNamespace(
        details={'base_price': 12345}, base_original_total=12345, final_total=12345,
        promo_discount_value=0, promo_discount_percent=0,
        selection=SimpleNamespace(period=SimpleNamespace(days=30)),
    )
    result = purchase_service.build_preview_payload(context, pricing)
    assert result['total_price_label'] == '123.45 تومان'
    assert result['balance_label'] == '2,000 تومان'
    assert result['can_purchase'] is True
