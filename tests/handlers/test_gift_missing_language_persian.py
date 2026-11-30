from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.handlers.subscription import gift


@pytest.mark.asyncio
async def test_gift_detail_without_language_uses_persian(monkeypatch):
    item = object()
    monkeypatch.setattr(gift, 'get_sender_gift', AsyncMock(return_value=item))
    monkeypatch.setattr(gift, 'resolve_gift_claim_channel', AsyncMock(return_value=('bot', None)))
    presentation = MagicMock(return_value=('جزئیات هدیه', None))
    monkeypatch.setattr(gift, 'build_gift_history_detail_presentation', presentation)
    callback = SimpleNamespace(data='gift_my_open:5', bot=object(),
                               message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
    await gift.handle_gift_my_open(callback, SimpleNamespace(id=1, language=None), AsyncMock(), AsyncMock())
    assert presentation.call_args.kwargs['language'] == 'fa'
    assert callback.message.edit_text.await_args.args[0] == 'جزئیات هدیه'
