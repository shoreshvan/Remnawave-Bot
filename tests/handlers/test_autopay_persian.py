from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.handlers.subscription import autopay
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.asyncio
async def test_autopay_days_without_language_are_persian(persian):
    callback = SimpleNamespace(message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
    await autopay.show_autopay_days(callback, SimpleNamespace(language=None))
    call = callback.message.edit_text.await_args
    assert call.args[0] == persian.t('AUTOPAY_SELECT_DAYS_PROMPT')
    assert call.kwargs['reply_markup'].inline_keyboard[0][0].text == '1 روز'


@pytest.mark.asyncio
async def test_autopay_without_subscription_and_language_is_persian(persian, monkeypatch):
    monkeypatch.setattr(autopay, '_resolve_subscription', AsyncMock(return_value=(None, None)))
    callback = SimpleNamespace(answer=AsyncMock())
    await autopay.handle_autopay_menu(callback, SimpleNamespace(language=None), AsyncMock())
    callback.answer.assert_awaited_once_with(persian.t('SUBSCRIPTION_ACTIVE_REQUIRED'), show_alert=True)


@pytest.mark.asyncio
async def test_purchase_back_to_traffic_without_language_is_persian(persian, monkeypatch):
    monkeypatch.setattr(type(autopay.settings), 'is_traffic_selectable', lambda self: True)
    keyboard = MagicMock(return_value=None)
    monkeypatch.setattr(autopay, 'get_traffic_packages_keyboard', keyboard)
    callback = SimpleNamespace(message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
    state = SimpleNamespace(get_state=AsyncMock(return_value=autopay.SubscriptionStates.selecting_countries.state),
                            set_state=AsyncMock())
    await autopay.handle_subscription_config_back(callback, state, SimpleNamespace(language=None), AsyncMock())
    assert callback.message.edit_text.await_args.args[0] == persian.SELECT_TRAFFIC
    keyboard.assert_called_once_with('fa')


@pytest.mark.asyncio
async def test_purchase_cancel_without_language_is_persian(persian, monkeypatch):
    from app.handlers import menu

    monkeypatch.setattr(autopay, 'clear_subscription_checkout_draft', AsyncMock())
    monkeypatch.setattr(autopay.user_cart_service, 'get_user_cart', AsyncMock(return_value=None))
    monkeypatch.setattr(autopay.user_cart_service, 'delete_user_cart', AsyncMock())
    monkeypatch.setattr(menu, 'show_main_menu', AsyncMock())
    callback = SimpleNamespace(answer=AsyncMock())
    await autopay.handle_subscription_cancel(callback, SimpleNamespace(clear=AsyncMock()),
                                            SimpleNamespace(id=1, language=None), AsyncMock())
    callback.answer.assert_awaited_once_with(persian.t('SUBSCRIPTION_UI_PURCHASE_CANCELLED'))


@pytest.mark.asyncio
async def test_empty_saved_cards_without_language_is_persian(persian, monkeypatch):
    monkeypatch.setattr(autopay, 'get_active_payment_methods_by_user', AsyncMock(return_value=[]))
    keyboard = MagicMock(return_value=None)
    monkeypatch.setattr(autopay, 'get_saved_cards_keyboard', keyboard)
    callback = SimpleNamespace(message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
    await autopay.handle_saved_cards_list(callback, SimpleNamespace(id=1, language=None), AsyncMock())
    assert callback.message.edit_text.await_args.args[0] == persian.t('SAVED_CARDS_EMPTY')
    keyboard.assert_called_once_with([], 'fa')


@pytest.mark.asyncio
@pytest.mark.parametrize('handler', [autopay.handle_unlink_card, autopay.handle_confirm_unlink])
async def test_invalid_card_request_without_language_is_persian(persian, handler):
    callback = SimpleNamespace(data='card_invalid', answer=AsyncMock())
    await handler(callback, SimpleNamespace(language=None), AsyncMock())
    callback.answer.assert_awaited_once_with(persian.t('INVALID_REQUEST'), show_alert=True)
