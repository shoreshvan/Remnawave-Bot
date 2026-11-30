from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.database.models import UserStatus
from app.middlewares import auth
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize(('case', 'key'), [
    ('missing', 'AUTH_START_REQUIRED'),
    ('blocked', 'AUTH_ACCOUNT_BLOCKED'),
    ('deleted', 'AUTH_ACCOUNT_DELETED'),
])
async def test_auth_message_is_persian(persian, monkeypatch, case, key):
    class Message:
        def __init__(self):
            self.from_user = SimpleNamespace(id=1, is_bot=False, language_code='fa')
            self.text = 'hello'
            self.answer = AsyncMock()

    class CallbackQuery:
        pass

    session = AsyncMock()
    session.__aenter__.return_value = session
    monkeypatch.setattr(auth, 'Message', Message)
    monkeypatch.setattr(auth, 'CallbackQuery', CallbackQuery)
    monkeypatch.setattr(auth, 'AsyncSessionLocal', lambda: session)
    monkeypatch.setattr(auth, 'is_support_handler', lambda *args, **kwargs: False)
    monkeypatch.setattr(auth, 'is_registration_process', lambda *args: False)
    db_user = None if case == 'missing' else SimpleNamespace(
        language='fa', status=UserStatus.BLOCKED.value if case == 'blocked' else UserStatus.DELETED.value
    )
    monkeypatch.setattr(auth, 'get_user_by_telegram_id', AsyncMock(return_value=db_user))
    monkeypatch.setattr(auth, '_is_blocked_non_admin', lambda user: case == 'blocked')
    event = Message()
    await auth.AuthMiddleware()(AsyncMock(), event, {})
    event.answer.assert_awaited_once_with(persian.t(key))
