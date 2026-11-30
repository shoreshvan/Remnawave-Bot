from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.cabinet.routes import coupon
from app.services.coupon_service import CouponRedemptionError
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize(('code', 'key'), [
    ('invalid', 'COUPON_REDEMPTION_INVALID'),
    ('expired', 'COUPON_REDEMPTION_EXPIRED'),
    ('already_redeemed_by_you', 'COUPON_REDEMPTION_ALREADY_REDEEMED_BY_YOU'),
    ('per_user_limit', 'COUPON_REDEMPTION_PER_USER_LIMIT'),
    ('internal', 'COUPON_REDEMPTION_INTERNAL'),
])
async def test_coupon_redemption_error_is_persian(persian, monkeypatch, code, key):
    monkeypatch.setattr(coupon, 'redeem_coupon', AsyncMock(side_effect=CouponRedemptionError(code)))
    with pytest.raises(HTTPException) as exc:
        await coupon.redeem_coupon_endpoint(SimpleNamespace(token='token'), SimpleNamespace(language=None), AsyncMock())
    assert exc.value.detail == {'code': code, 'message': persian.t(key)}
    assert exc.value.status_code == (500 if code == 'internal' else 400)


def test_coupon_wholesale_instructions_use_toman(persian):
    for key in ('ADMIN_COUPONS_UI_PROCESS_COUPON_BATCH_NAME_030', 'ADMIN_COUPONS_UI_PROCESS_COUPON_BATCH_PRICE_032'):
        assert 'تومان' in persian.t(key)
        assert 'روبل' not in persian.t(key)


@pytest.mark.asyncio
async def test_coupon_admin_no_tariff_without_language_is_persian(persian, monkeypatch):
    from app.handlers.admin import coupons

    monkeypatch.setattr(coupons, 'get_all_active_tariffs', AsyncMock(return_value=[]))
    callback = SimpleNamespace(answer=AsyncMock())
    handler = coupons.start_coupon_batch_creation.__wrapped__.__wrapped__
    await handler(callback, SimpleNamespace(language=None), AsyncMock())
    callback.answer.assert_awaited_once_with(
        persian.t('ADMIN_COUPONS_UI_START_COUPON_BATCH_CREATION_019'), show_alert=True
    )


def test_coupon_batch_amount_preserves_fractional_toman(persian, monkeypatch):
    from datetime import UTC, datetime
    from app.handlers.admin import coupons

    monkeypatch.setattr(coupons.settings, 'CURRENCY_SYMBOL', 'تومان')
    batch = SimpleNamespace(id=1, name='دسته', tariff=None, period_days=30, coupons_total=2,
                            wholesale_price_kopeks=200050, valid_until=None,
                            created_at=datetime.now(UTC), is_revoked=False, max_per_user=0)
    text = coupons._format_batch_card(batch, {}, language='fa')
    assert '2,000.5 تومان' in text and '4,001 تومان' in text
    assert 'روبل' not in text and '₽' not in text
