import pytest

from app.services.tariff_custom_traffic import parse_positive_rubles_to_kopeks
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.parametrize('key', [
    'ADMIN_TARIFF_EDIT_DAILY_PRICE', 'ADMIN_TARIFF_CREATE_DAILY_PRICE',
    'ADMIN_TARIFF_HELPER_DAY_PRICE_PROMPT', 'ADMIN_TARIFF_HELPER_INVALID_DAY_PRICE',
    'ADMIN_TARIFF_HELPER_TRAFFIC_PRICE_PROMPT', 'ADMIN_TARIFF_HELPER_INVALID_TRAFFIC_PRICE',
])
def test_tariff_price_prompts_use_toman(persian, key):
    text = persian.t(key)
    assert 'تومان' in text and 'روبل' not in text and '₽' not in text


@pytest.mark.parametrize(('amount', 'expected'), [('2000', 200000), ('2000.25', 200025)])
def test_tariff_price_input_keeps_existing_scale(amount, expected):
    assert parse_positive_rubles_to_kopeks(amount) == expected


@pytest.mark.parametrize('key', [
    'ADMIN_QUICK_PROMPT', 'ADMIN_QUICK_INVALID', 'ADMIN_CAMPAIGN_UI_045', 'ADMIN_CAMPAIGN_UI_086',
    'ADMIN_REFERRALS_UI_004', 'ADMIN_SERVER_UI_035', 'ADMIN_PROMOCODE_UI_009', 'ADMIN_PROMOCODE_UI_067',
    'ADMIN_PROMOCODE_UI_085', 'ADMIN_PROMOCODE_UI_087', 'ADMIN_REFERRAL_LEVEL_UI_048',
])
def test_admin_money_prompts_use_toman(persian, key):
    text = persian.t(key)
    assert 'تومان' in text and 'روبل' not in text and '₽' not in text


def test_quick_amounts_and_referral_units_use_toman(persian, monkeypatch):
    from app.handlers.admin import quick_amounts, referral_levels

    monkeypatch.setattr(quick_amounts.settings, 'CURRENCY_SYMBOL', 'تومان')
    assert quick_amounts._format_amounts_line([200000, 200050, 200025], 'fa') == (
        '2000 تومان, 2000.5 تومان, 2000.25 تومان'
    )
    fields = referral_levels._numeric_fields(persian)
    assert fields['referrer_fixed_kopeks'][1] == 'تومان'
    assert fields['referee_fixed_kopeks'][1] == 'تومان'
