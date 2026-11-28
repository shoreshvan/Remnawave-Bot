"""После действия над заявкой на вывод в группе карточка остаётся групповой.

«Одобрить»/«Отклонить» перерисовывали сообщение экраном личной админки:
«Профиль пользователя» и «⬅️ К списку» в общем чате открывали бы админку
прямо в группе. В группе после действия остаются только действия по новому
статусу (одобрена → «Деньги переведены»), в личке админа — как раньше.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram import types
from aiogram.enums import ChatType

import app.handlers.admin.referrals as admin_referrals
from app.config import Settings
from app.database.models import WithdrawalRequestStatus


def _request() -> MagicMock:
    request = MagicMock()
    request.id = 5
    request.user_id = 42
    request.status = WithdrawalRequestStatus.PENDING.value
    request.amount_kopeks = 50_000
    request.payment_details = 'карта 1234'
    request.risk_analysis = None
    request.created_at = datetime(2026, 9, 19, 12, 0, tzinfo=UTC)
    return request


def _user() -> MagicMock:
    user = MagicMock()
    user.id = 42
    user.telegram_id = 777
    user.full_name = 'Автор'
    user.email = None
    user.language = 'ru'
    return user


def _callback(chat_type: str) -> types.CallbackQuery:
    message = SimpleNamespace(chat=SimpleNamespace(type=chat_type), edit_text=AsyncMock())
    callback = types.CallbackQuery.model_construct(
        id='1', data='admin_withdrawal_approve_5',
        from_user=SimpleNamespace(id=1, username='admin'), message=message,
    )
    callback.as_(SimpleNamespace(send_message=AsyncMock()))
    object.__setattr__(callback, 'answer', AsyncMock())
    return callback


def _callbacks(markup) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]


@pytest.fixture
def approved(monkeypatch):
    monkeypatch.setattr(Settings, 'is_admin', lambda self, user_id: True)
    request = _request()

    async def approve(db, request_id, admin_id):
        request.status = WithdrawalRequestStatus.APPROVED.value
        return True, None

    monkeypatch.setattr(admin_referrals.referral_withdrawal_service, 'approve_request', approve)

    def render_analysis(analysis, *, language):
        assert language in {'ru', 'fa'}
        return ''

    monkeypatch.setattr(admin_referrals.referral_withdrawal_service, 'format_analysis_for_admin', render_analysis)
    monkeypatch.setattr(admin_referrals, 'get_user_by_id', AsyncMock(return_value=_user()))
    db = AsyncMock()
    db.execute = AsyncMock(return_value=MagicMock(scalar_one_or_none=lambda: request))
    return db


@pytest.mark.asyncio
async def test_approve_in_group_leaves_only_the_next_action(approved):
    callback = _callback(ChatType.SUPERGROUP)

    await admin_referrals.approve_withdrawal_request(callback, _user(), approved)

    callback.message.edit_text.assert_awaited_once()
    callbacks = _callbacks(callback.message.edit_text.await_args.kwargs['reply_markup'])
    assert callbacks == ['admin_withdrawal_complete_5']


@pytest.mark.asyncio
async def test_approve_in_private_keeps_profile_and_navigation(approved):
    callback = _callback(ChatType.PRIVATE)

    await admin_referrals.approve_withdrawal_request(callback, _user(), approved)

    callbacks = _callbacks(callback.message.edit_text.await_args.kwargs['reply_markup'])
    assert 'admin_withdrawal_complete_5' in callbacks
    assert 'admin_user_manage_42' in callbacks
    assert 'admin_withdrawal_requests' in callbacks


@pytest.mark.asyncio
async def test_persian_card_shows_exact_toman(approved):
    callback = _callback(ChatType.PRIVATE)
    admin = _user()
    admin.language = 'fa'
    request = approved.execute.return_value.scalar_one_or_none()
    request.amount_kopeks = 200050
    await admin_referrals.view_withdrawal_request(callback, admin, approved)
    text = callback.message.edit_text.await_args.args[0]
    assert '2' in text and '.5' in text and 'تومان' in text
    assert '₽' not in text


@pytest.mark.asyncio
async def test_persian_pending_list_and_button_use_toman(approved, monkeypatch):
    callback = _callback(ChatType.PRIVATE)
    admin = _user()
    admin.language = 'fa'
    request = approved.execute.return_value.scalar_one_or_none()
    request.amount_kopeks = 200050
    request.risk_score = 0
    monkeypatch.setattr(admin_referrals.referral_withdrawal_service, 'get_pending_requests', AsyncMock(return_value=[request]))
    await admin_referrals.show_pending_withdrawal_requests(callback, admin, approved)
    result = callback.message.edit_text.await_args
    assert '.5' in result.args[0] and 'تومان' in result.args[0]
    button = result.kwargs['reply_markup'].inline_keyboard[0][0]
    assert '.5' in button.text and 'تومان' in button.text and '₽' not in button.text


@pytest.mark.asyncio
async def test_approval_notification_uses_persian_when_user_language_missing(approved, monkeypatch):
    callback = _callback(ChatType.PRIVATE)
    recipient = _user()
    recipient.language = None
    monkeypatch.setattr(admin_referrals, 'get_user_by_id', AsyncMock(return_value=recipient))
    request = approved.execute.return_value.scalar_one_or_none()
    request.amount_kopeks = 200050
    await admin_referrals.approve_withdrawal_request(callback, _user(), approved)
    message = callback.bot.send_message.await_args.args[1]
    assert 'تأیید شد' in message and '.5' in message and 'تومان' in message
