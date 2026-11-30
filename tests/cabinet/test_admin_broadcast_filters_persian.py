import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.cabinet.routes import admin_broadcasts as broadcasts
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.asyncio
async def test_filters_and_buttons_use_admin_language(persian, monkeypatch):
    monkeypatch.setattr(broadcasts, 'get_target_users_count', AsyncMock(return_value=0))
    monkeypatch.setattr(broadcasts, '_get_tariff_user_counts', AsyncMock(return_value={}))
    monkeypatch.setattr(broadcasts, '_get_email_filter_count', AsyncMock(return_value=0))
    db = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(
        scalars=lambda: SimpleNamespace(all=lambda: [], __iter__=lambda self: iter([])))))
    admin = SimpleNamespace(language='fa')
    filters = await broadcasts.get_filters(admin=admin, db=db)
    buttons = await broadcasts.get_buttons(admin=admin)
    labels = [item.label for item in filters.filters + filters.custom_filters + buttons.buttons]
    assert labels and all(re.search(r'[\u0600-\u06ff]', label) for label in labels)
    assert all(not re.search(r'[А-Яа-яЁё]', label) for label in labels)


@pytest.mark.parametrize('error', list(broadcasts._AUDIENCE_ERROR_KEYS))
def test_audience_validation_errors_are_persian(persian, error):
    text = broadcasts._audience_error(ValueError(error), 'fa')
    assert re.search(r'[\u0600-\u06ff]', text)
    assert not re.search(r'[A-Za-zА-Яа-яЁё]', text)


@pytest.mark.asyncio
@pytest.mark.parametrize(('target', 'user', 'expected'), [
    ('promo_group_1', None, 'گروه تبلیغاتی'),
    ('user_1', None, 'کاربر پیدا نشد'),
    ('user_1', SimpleNamespace(email=None, email_verified=False, status='active'), 'ایمیل تأییدشده'),
    ('user_1', SimpleNamespace(email='a@example.com', email_verified=True, status='blocked'), 'فعال نیست'),
])
async def test_invalid_email_target_has_persian_reason(persian, target, user, expected):
    db = SimpleNamespace(get=AsyncMock(return_value=user))
    with pytest.raises(HTTPException) as exc:
        await broadcasts._ensure_email_scoped_target_exists(db, target, 'fa')
    assert expected in exc.value.detail


def test_long_media_caption_explains_persian_limit(persian):
    with pytest.raises(HTTPException) as exc:
        broadcasts._ensure_media_caption_fits('x' * 1025, 'fa')
    assert '1024' in exc.value.detail and 'متن' in exc.value.detail


@pytest.mark.asyncio
async def test_missing_broadcast_and_stopped_status_are_persian(persian):
    admin = SimpleNamespace(language='fa')
    db = SimpleNamespace(get=AsyncMock(return_value=None))
    with pytest.raises(HTTPException) as exc:
        await broadcasts.get_broadcast(1, admin=admin, db=db)
    assert exc.value.detail == persian.t('ADMIN_BROADCAST_NOT_FOUND')
    db.get.return_value = SimpleNamespace(status='completed')
    with pytest.raises(HTTPException) as exc:
        await broadcasts.stop_broadcast(1, admin=admin, db=db)
    assert exc.value.detail == persian.t('ADMIN_BROADCAST_NOT_RUNNING')
