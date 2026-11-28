"""Persian ticket notification text without changing user-authored content."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.cabinet.routes.ticket_notifications import _notification_response
from app.database.crud.ticket_notification import TicketNotificationCRUD
from app.services.support_settings_service import SupportSettingsService


@pytest.mark.asyncio
@pytest.mark.parametrize(('kind', 'expected'), [
    ('new', 'تیکت جدید #42: عنوان <کاربر>'),
    ('admin', 'پاسخ به تیکت #42: پیام <پشتیبان>...'),
    ('user', 'پاسخ کاربر در تیکت #42: پیام <پشتیبان>...'),
])
async def test_new_ticket_notification_is_persian(monkeypatch, kind, expected):
    monkeypatch.setattr(SupportSettingsService, 'get_cabinet_admin_notifications_enabled', lambda: True)
    monkeypatch.setattr(SupportSettingsService, 'get_cabinet_user_notifications_enabled', lambda: True)
    create = AsyncMock(return_value=object())
    monkeypatch.setattr(TicketNotificationCRUD, 'create', create)
    ticket = SimpleNamespace(id=42, user_id=7, title='عنوان <کاربر>')
    if kind == 'new':
        await TicketNotificationCRUD.create_admin_notification_for_new_ticket(None, ticket)
    elif kind == 'admin':
        await TicketNotificationCRUD.create_user_notification_for_admin_reply(None, ticket, 'پیام <پشتیبان>')
    else:
        await TicketNotificationCRUD.create_admin_notification_for_user_reply(None, ticket, 'پیام <پشتیبان>')
    assert create.await_args.kwargs['message'] == expected
    assert create.await_args.kwargs['ticket_id'] == 42


@pytest.mark.parametrize(('kind', 'old', 'expected'), [
    ('new_ticket', 'Новый тикет #42: Custom title', 'تیکت جدید #42: Custom title'),
    ('admin_reply', 'Ответ на тикет #42: Custom reply...', 'پاسخ به تیکت #42: Custom reply...'),
    ('user_reply', 'Ответ в тикете #42: پیام شخصی...', 'پاسخ کاربر در تیکت #42: پیام شخصی...'),
])
def test_legacy_notifications_are_localized_at_read_without_modification(kind, old, expected):
    notification = SimpleNamespace(id=1, ticket_id=42, notification_type=kind, message=old,
                                   is_read=False, created_at=datetime.now(UTC), read_at=None)
    assert _notification_response(notification, 'fa').message == expected
    assert notification.message == old
    assert _notification_response(notification, 'ru').message == old


def test_custom_notification_does_not_get_rewritten():
    notification = SimpleNamespace(id=1, ticket_id=42, notification_type='admin_reply', message='متن دلخواه',
                                   is_read=False, created_at=datetime.now(UTC), read_at=None)
    assert _notification_response(notification, 'fa').message == 'متن دلخواه'
