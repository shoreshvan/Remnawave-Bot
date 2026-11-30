from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from app.cabinet.routes import reminders
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.asyncio
async def test_reminder_default_language_is_persian(monkeypatch):
    cards = AsyncMock(return_value=[])
    monkeypatch.setattr(reminders, 'active_cards_for_user', cards)
    app = FastAPI()
    app.include_router(reminders.router)
    app.dependency_overrides[reminders.get_cabinet_db] = lambda: object()
    app.dependency_overrides[reminders.get_current_cabinet_user] = lambda: SimpleNamespace(id=1)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.get('/reminders/active')
    assert response.status_code == 200 and response.json() == []
    assert cards.await_args.kwargs['lang'] == 'fa'


@pytest.mark.asyncio
async def test_missing_reminder_is_persian(persian, monkeypatch):
    monkeypatch.setattr(reminders, 'dismiss_reminder', AsyncMock(return_value=False))
    with pytest.raises(HTTPException) as exc:
        await reminders.dismiss(1, SimpleNamespace(language=None), AsyncMock())
    assert exc.value.status_code == 404
    assert exc.value.detail == persian.t('CABINET_REMINDER_NOT_FOUND')
