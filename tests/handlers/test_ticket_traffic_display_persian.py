from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.handlers import tickets
from app.keyboards import inline
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.asyncio
async def test_ticket_detail_renders_persian_and_preserves_user_text(persian, monkeypatch):
    message = SimpleNamespace(is_user_message=True, message_text='متن کاربر', created_at=datetime.now(UTC))
    ticket = SimpleNamespace(id=5, user_id=1, title='عنوان کاربر', status='open', status_emoji='🟢',
                             created_at=datetime.now(UTC), messages=[message], is_closed=False)
    monkeypatch.setattr(tickets.TicketCRUD, 'get_ticket_by_id', AsyncMock(return_value=ticket))
    monkeypatch.setattr(tickets, 'get_ticket_media', lambda msg: [{'type': 'video'}])
    edit = AsyncMock()
    monkeypatch.setattr(tickets, 'safe_edit_or_resend', edit)
    callback = SimpleNamespace(data='view_ticket_5', message=SimpleNamespace(), answer=AsyncMock())
    await tickets.view_ticket(callback, SimpleNamespace(id=1, language='fa'), AsyncMock())
    text = edit.await_args.args[1]
    assert 'عنوان کاربر' in text and 'متن کاربر' in text and 'پیام‌ها' in text and 'ویدیو' in text
    assert 'Тикет' not in text and 'Сообщения' not in text and 'видео' not in text


def test_traffic_package_buttons_are_persian_and_keep_fraction(persian, monkeypatch):
    monkeypatch.setattr(inline.settings, 'CURRENCY_SYMBOL', 'تومان')
    monkeypatch.setattr(type(inline.settings), 'get_traffic_topup_packages', lambda self: [
        {'gb': 10, 'price': 200050, 'enabled': True},
    ])
    for keyboard in (inline.get_add_traffic_keyboard('fa'),
                     inline.get_add_traffic_keyboard_from_tariff('fa', {10: 200050})):
        label = keyboard.inline_keyboard[0][0].text
        assert 'گیگابایت' in label and '2٬000.5' in label and 'تومان' in label
        assert 'трафика' not in label and '₽' not in label


def test_previous_traffic_purchase_description_is_persian(persian):
    from app.utils.transaction_description import localize_transaction_description

    assert localize_transaction_description('Добавление 10 ГБ трафика', 'fa') == 'خرید 10 گیگ ترافیک'
