from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.handlers import referral
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.asyncio
async def test_withdraw_all_button_preserves_fraction(monkeypatch, persian):
    monkeypatch.setattr(referral.referral_withdrawal_service, 'can_request_withdrawal',
                        AsyncMock(return_value=(True, '', {'available_total': 200050})))
    show = AsyncMock()
    monkeypatch.setattr(referral, 'edit_or_answer_photo', show)
    callback = SimpleNamespace(answer=AsyncMock())
    state = SimpleNamespace(update_data=AsyncMock(), set_state=AsyncMock())
    await referral.start_withdrawal_request(callback, SimpleNamespace(id=1, language='fa'), AsyncMock(), state)
    text, keyboard = show.await_args.args[1:]
    assert '2' in text and '.5' in text and 'تومان' in text
    assert '.5' in keyboard.inline_keyboard[0][0].text
    assert keyboard.inline_keyboard[0][0].callback_data == 'referral_withdrawal_amount_200050'


@pytest.mark.asyncio
async def test_withdrawal_details_prompt_requests_gram_wallet(monkeypatch, persian):
    show = AsyncMock()
    monkeypatch.setattr(referral, 'edit_or_answer_photo', show)
    callback = SimpleNamespace(data='referral_withdrawal_amount_200050', answer=AsyncMock())
    state = SimpleNamespace(update_data=AsyncMock(), set_state=AsyncMock())
    await referral.process_withdrawal_amount_callback(callback, SimpleNamespace(language='fa'), AsyncMock(), state)
    text = show.await_args.args[1]
    assert 'آدرس ولت Gram' in text
    assert 'SBP' not in text and 'Sberbank' not in text


@pytest.mark.asyncio
async def test_confirmation_sends_persian_admin_notice_and_success(monkeypatch, persian):
    request = SimpleNamespace(id=7, status='pending', risk_analysis=None)
    create = AsyncMock(return_value=(request, ''))
    monkeypatch.setattr(referral.referral_withdrawal_service, 'create_withdrawal_request', create)
    notifier = SimpleNamespace(_notification_texts=AsyncMock(return_value=persian),
                               resolve_recipient_role=lambda: 'admin', send_admin_notification=AsyncMock())
    monkeypatch.setattr(referral, 'AdminNotificationService', lambda bot: notifier)
    monkeypatch.setattr(referral.settings, 'REFERRAL_WITHDRAWAL_NOTIFICATIONS_TOPIC_ID', None)
    show = AsyncMock()
    monkeypatch.setattr(referral, 'edit_or_answer_photo', show)
    callback = SimpleNamespace(answer=AsyncMock(), bot=AsyncMock())
    state = SimpleNamespace(get_data=AsyncMock(return_value={'withdrawal_amount': 200050,
                                                             'payment_details': 'wallet-address-123'}),
                            clear=AsyncMock())
    user = SimpleNamespace(id=1, language='fa', telegram_id=123, email=None, full_name='کاربر')
    await referral.confirm_withdrawal_request(callback, user, AsyncMock(), state)
    notice = notifier.send_admin_notification.await_args
    assert '.5' in notice.args[0] and 'تومان' in notice.args[0]
    assert 'wallet-address-123' in notice.args[0]
    assert notice.kwargs['reply_markup'].inline_keyboard
    assert 'درخواست #7' in show.await_args.args[1]
    callback.answer.assert_awaited_once()
