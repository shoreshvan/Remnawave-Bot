"""Persian cancellation of the auto-sync schedule editor."""
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.handlers.admin import remnawave
from app.localization.texts import get_texts


@pytest.mark.asyncio
async def test_persian_cancel_keeps_the_schedule(monkeypatch):
    monkeypatch.setattr(remnawave.remnawave_sync_service, 'get_status', lambda: object())
    monkeypatch.setattr(remnawave, '_build_auto_sync_view', lambda status, language: ('نمای تنظیمات', None))
    setter = AsyncMock()
    monkeypatch.setattr(remnawave.bot_configuration_service, 'set_value', setter)
    state = SimpleNamespace(get_data=AsyncMock(return_value={}), clear=AsyncMock())
    message = SimpleNamespace(text='لغو', chat=SimpleNamespace(id=1), answer=AsyncMock())
    await inspect.unwrap(remnawave.save_auto_sync_schedule)(message, SimpleNamespace(language=None), AsyncMock(), state)
    state.clear.assert_awaited_once()
    setter.assert_not_awaited()
    assert 'لغو شد' in message.answer.await_args.args[0]
    assert '<b>لغو</b>' in get_texts('fa').t('ADMIN_REMNAWAVE_UI_PROMPT_AUTO_SYNC_SCHEDULE_198')
