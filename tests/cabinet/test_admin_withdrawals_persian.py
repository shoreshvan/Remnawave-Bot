from types import SimpleNamespace
from unittest.mock import AsyncMock
import json

import pytest
from fastapi import HTTPException

from app.cabinet.routes import admin_withdrawals
from app.services.referral_withdrawal_service import ReferralWithdrawalService, localize_withdrawal_detail
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize(('route', 'method', 'error'), [
    ('approve', 'approve_request', 'Заявка не найдена'),
    ('reject', 'reject_request', 'Заявка уже обработана'),
    ('complete', 'complete_request', 'Заявка не в статусе "одобрена"'),
])
async def test_admin_action_returns_persian_error(monkeypatch, persian, route, method, error):
    monkeypatch.setattr(admin_withdrawals.referral_withdrawal_service, method, AsyncMock(return_value=(False, error)))
    admin = SimpleNamespace(id=1, language='fa')
    args = {'withdrawal_id': 1, 'admin': admin, 'db': AsyncMock()}
    if route != 'complete':
        args['request'] = SimpleNamespace(comment=None)
    with pytest.raises(HTTPException) as exc:
        await getattr(admin_withdrawals, f'{route}_withdrawal')(**args)
    assert exc.value.status_code == 400
    assert exc.value.detail == localize_withdrawal_detail(error, 'fa')
    assert 'درخواست' in exc.value.detail


@pytest.mark.asyncio
async def test_insufficient_balance_keeps_fraction(monkeypatch, persian):
    request = SimpleNamespace(user_id=1, amount_kopeks=200000, status='pending')
    user = SimpleNamespace(balance_kopeks=100025)
    db = AsyncMock()
    db.execute.side_effect = [SimpleNamespace(scalar_one_or_none=lambda: request),
                              SimpleNamespace(scalar_one_or_none=lambda: user)]
    success, error = await ReferralWithdrawalService().approve_request(db, 1, 2)
    assert not success
    assert localize_withdrawal_detail(error, 'fa') == 'موجودی کافی نیست. موجودی: 1٬000.25تومان'
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_saved_risk_flags_are_localized_without_changing_saved_data(persian):
    raw = json.dumps({'recommendation_text': '🟢 Можно одобрить', 'flags': ['⚠️ Весь доход от одного реферала'],
                      'details': {'suspicious_referrals': [{'flags': ['сумма 100₽']}]}})
    withdrawal = SimpleNamespace(id=1, user_id=2, amount_kopeks=10000, status='pending', risk_score=0,
                                 risk_analysis=raw, payment_details='card', admin_comment=None, created_at=None,
                                 processed_at=None)
    db = AsyncMock()
    db.get.side_effect = [withdrawal, None]
    db.execute.return_value = SimpleNamespace(scalar=lambda: 0)
    # The response model requires a real creation time.
    from datetime import datetime, timezone
    withdrawal.created_at = datetime.now(timezone.utc)
    result = await admin_withdrawals.get_withdrawal_detail(1, admin=SimpleNamespace(language='fa'), db=db)
    assert 'تأیید' in result.risk_analysis['recommendation_text']
    assert 'تومان' in result.risk_analysis['details']['suspicious_referrals'][0]['flags'][0]
    assert withdrawal.risk_analysis == raw


@pytest.mark.parametrize('raw', [
    '🔴 Пополнил 1000.25 تومان, но ничего не покупал!',
    '🟠 Пополнил 1000.25 تومان, потратил только 10.5 تومان',
    'сумма 1000.25 تومان',
    '⚠️ 21 начислений за неделю (1000.25 تومان)',
])
def test_newly_generated_risk_flags_are_persian(persian, raw):
    value = localize_withdrawal_detail(raw, 'fa')
    assert 'تومان' in value
    assert not any('а' <= char <= 'я' or 'А' <= char <= 'Я' for char in value)


def test_rejection_email_does_not_claim_a_refund(persian):
    from app.cabinet.services.email_templates import EmailNotificationTemplates

    body = persian.t('EMAIL_WITHDRAWAL_REJECTED_BODY')
    assert 'موجودی شما تغییری نکرده است' in body
    assert 'بازگشت' not in body
    email = EmailNotificationTemplates()._withdrawal_rejected_template('fa', {'formatted_amount': '۱۰۰ تومان'})
    assert 'موجودی شما تغییری نکرده است' in email['body_html']
    assert 'بازگردانده' not in email['body_html']
