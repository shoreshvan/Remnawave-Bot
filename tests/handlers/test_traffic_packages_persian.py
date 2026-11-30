from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.handlers.subscription import traffic
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize(('handler', 'key'), [
    (traffic.handle_reset_traffic, 'SUBSCRIPTION_UI_FIXED_TRAFFIC_RESET'),
    (traffic.confirm_reset_traffic, 'SUBSCRIPTION_UI_FIXED_TRAFFIC'),
])
async def test_blocked_traffic_reset_without_language_is_persian(persian, monkeypatch, handler, key):
    monkeypatch.setattr(type(traffic.settings), 'is_traffic_topup_blocked', lambda self: True)
    callback = SimpleNamespace(answer=AsyncMock())
    await handler(callback, SimpleNamespace(language=None), AsyncMock())
    callback.answer.assert_awaited_once_with(persian.t(key), show_alert=True)


@pytest.mark.asyncio
async def test_missing_traffic_packages_without_language_is_persian(persian):
    callback = SimpleNamespace(answer=AsyncMock())
    await traffic.handle_no_traffic_packages(callback, SimpleNamespace(language=None))
    callback.answer.assert_awaited_once_with(persian.t('SUBSCRIPTION_UI_NO_TRAFFIC_PACKAGES'), show_alert=True)


@pytest.mark.asyncio
async def test_unchanged_traffic_without_language_is_persian(persian, monkeypatch):
    subscription = SimpleNamespace(traffic_limit_gb=10, purchased_traffic_gb=0)
    monkeypatch.setattr(traffic, '_resolve_subscription', AsyncMock(return_value=(subscription, None)))
    callback = SimpleNamespace(data='switch_traffic_10', answer=AsyncMock())
    await traffic.confirm_switch_traffic(callback, SimpleNamespace(language=None), AsyncMock())
    callback.answer.assert_awaited_once_with(persian.t('SUBSCRIPTION_UI_TRAFFIC_UNCHANGED'), show_alert=True)


@pytest.mark.asyncio
async def test_select_traffic_without_language_uses_persian(persian, monkeypatch):
    monkeypatch.setattr(type(traffic.settings), 'get_traffic_price', lambda self, gb: 100)
    monkeypatch.setattr(type(traffic.settings), 'is_devices_selection_enabled', lambda self: True)
    monkeypatch.setattr(traffic, '_should_show_countries_management', AsyncMock(return_value=False))
    countries = AsyncMock(return_value=[])
    monkeypatch.setattr(traffic, '_get_available_countries', countries)
    keyboard = MagicMock(return_value=None)
    monkeypatch.setattr(traffic, 'get_devices_keyboard', keyboard)
    state = SimpleNamespace(get_data=AsyncMock(return_value={'total_price': 0}), set_data=AsyncMock(),
                            set_state=AsyncMock())
    callback = SimpleNamespace(data='traffic_10', message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
    await traffic.select_traffic(callback, state, SimpleNamespace(language=None, promo_group_id=None))
    assert callback.message.edit_text.await_args.args[0] == persian.SELECT_DEVICES
    assert countries.await_args.kwargs['language'] == 'fa'
    assert keyboard.call_args.args[1] == 'fa'


@pytest.mark.asyncio
async def test_traffic_package_info_uses_toman_without_rounding(persian, monkeypatch):
    monkeypatch.setattr(traffic.settings, 'CURRENCY_SYMBOL', 'تومان')
    monkeypatch.setattr(type(traffic.settings), 'get_traffic_packages', lambda self: [
        {'gb': 10, 'price': 200050, 'enabled': True},
        {'gb': 20, 'price': 300000, 'enabled': False},
    ])
    text = await traffic.get_traffic_packages_info('fa')
    assert '2٬000.5 تومان' in text and '3٬000 تومان' in text and '₽' not in text


@pytest.mark.asyncio
async def test_traffic_package_failure_hides_raw_error(persian, monkeypatch):
    def fail(_self):
        raise RuntimeError('provider-private-error')
    monkeypatch.setattr(type(traffic.settings), 'get_traffic_packages', fail)
    text = await traffic.get_traffic_packages_info('fa')
    assert text == persian.t('SUBSCRIPTION_UI_PACKAGES_INFO_UNAVAILABLE')
    assert 'provider-private-error' not in text
