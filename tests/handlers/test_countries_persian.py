from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.handlers.subscription import countries
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.asyncio
async def test_server_management_unavailable_without_language_is_persian(persian, monkeypatch):
    monkeypatch.setattr(countries, '_should_show_countries_management', AsyncMock(return_value=False))
    callback = SimpleNamespace(answer=AsyncMock())
    await countries.handle_add_countries(callback, SimpleNamespace(language=None), AsyncMock(), AsyncMock())
    callback.answer.assert_awaited_once_with(persian.t('COUNTRY_MANAGEMENT_UNAVAILABLE'), show_alert=True)


@pytest.mark.asyncio
async def test_server_selection_stale_without_language_is_persian(persian):
    callback = SimpleNamespace(data='country_one', answer=AsyncMock())
    state = SimpleNamespace(get_data=AsyncMock(return_value={}))
    await countries.select_country(callback, state, SimpleNamespace(language=None), AsyncMock())
    callback.answer.assert_awaited_once_with(persian.t('SUBSCRIPTION_UI_CHECKOUT_STALE'), show_alert=True)


@pytest.mark.asyncio
async def test_continue_server_selection_without_language_is_persian(persian, monkeypatch):
    monkeypatch.setattr(type(countries.settings), 'is_devices_selection_enabled', lambda self: True)
    keyboard = MagicMock(return_value=None)
    monkeypatch.setattr(countries, 'get_devices_keyboard', keyboard)
    callback = SimpleNamespace(message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
    state = SimpleNamespace(get_data=AsyncMock(return_value={'countries': ['one']}), set_state=AsyncMock())
    await countries.countries_continue(callback, state, SimpleNamespace(language=None))
    assert callback.message.edit_text.await_args.args[0] == persian.SELECT_DEVICES
    assert keyboard.call_args.args[1] == 'fa'
