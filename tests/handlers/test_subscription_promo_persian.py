from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.handlers.subscription import promo
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.asyncio
async def test_missing_offer_without_language_is_persian(persian):
    callback = SimpleNamespace(data='offer_invalid', answer=AsyncMock())
    await promo.claim_discount_offer(callback, SimpleNamespace(language=None), AsyncMock())
    callback.answer.assert_awaited_once_with(persian.t('DISCOUNT_CLAIM_NOT_FOUND'), show_alert=True)


@pytest.mark.asyncio
async def test_discount_period_without_language_is_persian(persian):
    group = SimpleNamespace(server_discount_percent=0, traffic_discount_percent=0,
                            device_discount_percent=0, period_discounts={'30': 10},
                            get_discount_percent=MagicMock(return_value=10))
    user = SimpleNamespace(language=None, get_primary_promo_group=lambda: group)
    result = await promo._build_promo_group_discount_text(user)
    assert 'تخفیف' in result and '10' in result
    assert promo.format_period_description(30, 'fa') in result
