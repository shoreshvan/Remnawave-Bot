from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.handlers.subscription import revoke
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.asyncio
async def test_revoke_warning_without_language_is_persian(persian, monkeypatch):
    monkeypatch.setattr(type(revoke.settings), 'is_subscription_revoke_enabled', lambda self: True)
    monkeypatch.setattr(revoke, '_check_revoke_cooldown', lambda subscription: None)
    callback = SimpleNamespace(message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
    user = SimpleNamespace(language=None, subscription=SimpleNamespace(is_active=True))
    await revoke.start_subscription_revoke(callback, user, AsyncMock())
    args = callback.message.edit_text.await_args
    assert args.args[0] == persian.t('SUBSCRIPTION_REVOKE_WARNING')
    buttons = args.kwargs['reply_markup'].inline_keyboard
    assert buttons[0][0].text == persian.t('SUBSCRIPTION_REVOKE_CONFIRM_BTN')
    assert buttons[1][0].text == persian.BACK


@pytest.mark.asyncio
@pytest.mark.parametrize('handler', [revoke.start_subscription_revoke, revoke.confirm_subscription_revoke])
async def test_revoke_disabled_without_language_is_persian(persian, monkeypatch, handler):
    monkeypatch.setattr(type(revoke.settings), 'is_subscription_revoke_enabled', lambda self: False)
    callback = SimpleNamespace(message=SimpleNamespace(), answer=AsyncMock())
    await handler(callback, SimpleNamespace(language=None), AsyncMock())
    callback.answer.assert_awaited_once_with(persian.t('SUBSCRIPTION_REVOKE_DISABLED'), show_alert=True)
