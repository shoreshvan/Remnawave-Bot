from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.handlers import start


@pytest.mark.asyncio
async def test_missing_persian_policy_blocks_registration_without_showing_default(monkeypatch):
    monkeypatch.setattr(start.settings, 'DEFAULT_LANGUAGE', 'ru')
    policy = SimpleNamespace(is_enabled=True, content='Русский текст')
    get_policy = AsyncMock(side_effect=[None, policy])
    monkeypatch.setattr(start.PrivacyPolicyService, 'get_policy', get_policy)
    callback = SimpleNamespace(message=SimpleNamespace(answer=AsyncMock()))
    state = SimpleNamespace(set_state=AsyncMock())

    assert await start._show_privacy_policy_after_rules(callback, state, AsyncMock(), 'fa') is True
    text = callback.message.answer.await_args.args[0]
    assert 'فارسی' in text and 'Русский' not in text
    state.set_state.assert_not_awaited()
    assert all(call.kwargs['fallback'] is False for call in get_policy.await_args_list)


@pytest.mark.asyncio
async def test_disabled_default_policy_does_not_block_registration(monkeypatch):
    monkeypatch.setattr(start.settings, 'DEFAULT_LANGUAGE', 'ru')
    monkeypatch.setattr(start.PrivacyPolicyService, 'get_policy', AsyncMock(side_effect=[None, SimpleNamespace(is_enabled=False)]))
    callback = SimpleNamespace(message=SimpleNamespace(answer=AsyncMock()))
    assert await start._show_privacy_policy_after_rules(callback, AsyncMock(), AsyncMock(), 'fa') is False
    callback.message.answer.assert_not_awaited()


@pytest.mark.asyncio
async def test_empty_persian_policy_blocks_registration(monkeypatch):
    monkeypatch.setattr(start.PrivacyPolicyService, 'get_policy', AsyncMock(return_value=SimpleNamespace(is_enabled=True, content='')))
    callback = SimpleNamespace(message=SimpleNamespace(answer=AsyncMock()))
    assert await start._show_privacy_policy_after_rules(callback, AsyncMock(), AsyncMock(), 'fa') is True
    assert 'فارسی' in callback.message.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_policy_delivery_failure_does_not_bypass_persian_consent(monkeypatch):
    monkeypatch.setattr(start.PrivacyPolicyService, 'get_policy', AsyncMock(return_value=SimpleNamespace(is_enabled=True, content='سیاست حریم خصوصی')))
    monkeypatch.setattr(start, 'edit_long_text', AsyncMock(side_effect=RuntimeError('failed')))
    monkeypatch.setattr(start, 'answer_long_text', AsyncMock(side_effect=RuntimeError('failed')))
    callback = SimpleNamespace(message=AsyncMock(), from_user=SimpleNamespace(id=1))
    assert await start._show_privacy_policy_after_rules(callback, AsyncMock(), AsyncMock(), 'fa') is True
