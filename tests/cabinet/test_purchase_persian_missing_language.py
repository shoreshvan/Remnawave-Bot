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
    assert result['breakdown'][0]['value'] == '123.45 تومان'
    assert result['per_month_price_label'] == '123.45 تومان'
    assert result['can_purchase'] is True


def test_purchase_preview_breakdown_and_discounts_preserve_fraction(persian):
    context = SimpleNamespace(user=SimpleNamespace(language='fa'), balance_kopeks=100000)
    pricing = SimpleNamespace(
        details={'base_price': 10025, 'total_traffic_price': 2025, 'total_servers_price': 3050,
                 'total_devices_price': 4075, 'base_discount_total': 125, 'base_discount_percent': 1},
        base_original_total=19300, final_total=19175, promo_discount_value=0, promo_discount_percent=0,
        selection=SimpleNamespace(period=SimpleNamespace(days=30)),
    )
    result = purchase_service.build_preview_payload(context, pricing)
    values = [item['value'] for item in result['breakdown']]
    assert values == ['100.25 تومان', '20.25 تومان', '30.5 تومان', '40.75 تومان']
    assert '1.25 تومان' in result['discount_lines'][0]
    assert result['total_price_label'] == '191.75 تومان'
