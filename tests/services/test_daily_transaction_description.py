import pytest

from app.webapi.routes.miniapp import purchase_tariff_endpoint
from app.localization.texts import get_texts
from app.utils.transaction_description import localize_transaction_description
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.parametrize('method', ['atlaspay', 'hooshpay', 'tonpays', 'nowpayments'])
def test_gateway_deposit_preserves_merchant_label(method, persian):
    assert localize_transaction_description('Пополнение через فروشگاه من', 'fa', method) == 'شارژ از طریق فروشگاه من'


def test_legacy_daily_purchase_preserves_tariff_name():
    assert localize_transaction_description(
        'Покупка суточного тарифа روزانه (پیشرفته) (первый день)', 'fa'
    ) == 'خرید تعرفهٔ روزانهٔ «روزانه (پیشرفته)» (روز اول)'


def test_unrelated_and_empty_descriptions_unchanged():
    for value in (None, '', 'پرداخت دستی', 'Покупка другого тарифа'):
        assert localize_transaction_description(value, 'fa') == value


def test_russian_daily_purchase_unchanged():
    value = 'Покупка суточного тарифа Test (первый день)'
    assert localize_transaction_description(value, 'ru') == value


def test_old_cabinet_charge_shows_plan_and_both_discounts(persian):
    stored = "Покупка тарифа 'ویژه' на 30 дней (скидка 10%) (промо -5%)"
    assert localize_transaction_description(stored, 'fa') == (
        'خرید تعرفهٔ «ویژه» به مدت 30 روز'
        + persian.t('TARIFF_PURCHASE_DISCOUNT_SUFFIX').format(percent=10)
        + persian.t('TARIFF_PURCHASE_PROMO_SUFFIX').format(percent=5)
    )


@pytest.mark.parametrize(('stored', 'expected'), [
    ("Смена тарифа администратором на 'طرح O'Brien'", "تغییر تعرفه توسط مدیر به «طرح O'Brien»"),
    ('Покупка тарифа طرح на 10 на 30 дней (администратор)', 'خرید تعرفهٔ «طرح на 10» به مدت 30 روز (توسط مدیر)'),
])
def test_admin_tariff_history_preserves_plan_name(stored, expected, persian):
    assert localize_transaction_description(stored, 'fa') == expected


def test_daily_price_has_grouping_without_decimal_zeros():
    assert get_texts('fa').t('SUBSCRIPTION_UI_DAILY_PRICE').format(price=20000.0) == 'قیمت: 20,000 تومان/روز'


@pytest.mark.parametrize(('suffix', 'expected'), [
    ('', 'پرداخت روزانهٔ تعرفهٔ «ویژه»'),
    (' (возобновление)', 'پرداخت روزانهٔ تعرفهٔ «ویژه» (از سرگیری)'),
    (' (авто-возобновление)', 'پرداخت روزانهٔ تعرفهٔ «ویژه» (ازسرگیری خودکار)'),
])
def test_daily_debit_history_in_persian(suffix, expected, persian):
    assert localize_transaction_description('Суточная оплата тарифа «ویژه»' + suffix, 'fa') == expected


def test_old_traffic_topup_receipts(persian):
    stored = 'Докупка 10 ГБ трафика'
    assert localize_transaction_description(stored, 'fa') == 'خرید 10 گیگابایت ترافیک'
    assert localize_transaction_description(stored + ' (скидка 12.5%)', 'fa') == 'خرید 10 گیگابایت ترافیک (تخفیف 12.5٪)'


@pytest.mark.parametrize(('stored', 'expected'), [
    ("Переход на тариф 'ویژه'", 'تغییر به تعرفهٔ «ویژه»'),
    ("Переход на тариф 'ویژه' (доплата за 3 дней)", 'تغییر به تعرفهٔ «ویژه» (پرداخت مابه‌التفاوت برای 3 روز)'),
    ("Переход с суточного на тариф 'ویژه' (30 дней)", 'تغییر از تعرفهٔ روزانه به «ویژه» (30 روز)'),
])
def test_miniapp_switch_receipts(stored, expected, persian):
    assert localize_transaction_description(stored, 'fa') == expected


def test_first_day_miniapp_activation_receipt(persian):
    assert localize_transaction_description("Активация суточного тарифа 'ویژه' (первый день)", 'fa') == (
        'فعال‌سازی تعرفهٔ روزانهٔ «ویژه» (روز اول)'
    )


def test_miniapp_activation_response_uses_persian_catalog(persian):
    import ast
    import inspect
    from types import SimpleNamespace


    tree = ast.parse(inspect.getsource(purchase_tariff_endpoint))
    response = next(node.value for node in ast.walk(tree) if isinstance(node, ast.Return))
    message = next(arg.value for arg in response.keywords if arg.arg == 'message')
    context = {'texts': persian, 'tariff': SimpleNamespace(name='ویژه')}
    assert eval(compile(ast.Expression(message), '<activation>', 'eval'), context) == 'تعرفهٔ «ویژه» با موفقیت فعال شد'


def test_promo_bonus_history_preserves_code(persian):
    assert localize_transaction_description('Бонус по промокоду VIP-25', 'fa') == 'پاداش کد تخفیف VIP-25'


@pytest.mark.parametrize(('stored', 'expected'), [
    ('Gift: طرح ویژه (30d)', 'هدیه: طرح ویژه (30 روز)'),
    ('Gift: طرح (آزمایشی) (7d) -> @friend', 'هدیه: طرح (آزمایشی) (7 روز) -> @friend'),
])
def test_gift_receipt_history_is_persian(stored, expected, persian):
    assert localize_transaction_description(stored, 'fa') == expected


def test_classic_purchase_history_is_persian(persian):
    assert localize_transaction_description('Покупка подписки на 30 дней', 'fa') == 'خرید اشتراک به مدت 30 روز'


@pytest.mark.parametrize(('stored', 'expected'), [
    ('Покупка подписки на 30 дней (администратор)', 'خرید اشتراک به مدت 30 روز (توسط ادمین)'),
    ('Продление подписки на 30 дней (администратор)', 'تمدید اشتراک به مدت 30 روز (توسط ادمین)'),
    ('Продление подписки на 30 дней (طرح ویژه)', 'تمدید اشتراک «طرح ویژه» به مدت 30 روز'),
])
def test_legacy_admin_and_named_renewal_receipts(stored, expected, persian):
    assert localize_transaction_description(stored, 'fa') == expected
    assert localize_transaction_description(stored, 'ru') == stored


@pytest.mark.parametrize(('stored', 'expected'), [
    ("Переход на суточный тариф 'ویژه'", "تغییر به تعرفهٔ روزانهٔ 'ویژه'"),
    ("Переход на тариф 'ویژه' (доплата за 15 дней) (скидка 10%)",
     "تغییر به تعرفهٔ 'ویژه' (پرداخت اضافی برای 15 روز) (تخفیف ⁦10%⁩)"),
])
def test_cabinet_switch_legacy_description(stored, expected, persian):
    assert localize_transaction_description(stored, 'fa') == expected


def test_legacy_cabinet_traffic_upgrade_is_persian(persian):
    assert localize_transaction_description('Traffic upgrade from 10GB to 20GB', 'fa') == (
        'ارتقای ترافیک از 10 گیگ به 20 گیگ'
    )
