from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.cabinet.routes.subscription_modules import servers
from app.database.crud import server_squad, user as user_crud
from app.services.pricing_engine import PricingEngine
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.asyncio
async def test_server_insufficient_balance_uses_persian_and_exact_toman(monkeypatch, persian):
    user = SimpleNamespace(id=1, language=None, promo_group_id=None, balance_kopeks=200000)
    subscription = SimpleNamespace(is_trial=False, connected_squads=[], end_date=datetime.now(UTC) + timedelta(days=30))
    server = SimpleNamespace(squad_uuid='a', display_name='تهران', price_kopeks=250000)
    monkeypatch.setattr(servers, 'resolve_subscription', AsyncMock(return_value=subscription))
    monkeypatch.setattr(server_squad, 'get_available_server_squads', AsyncMock(return_value=[server]))
    monkeypatch.setattr(user_crud, 'lock_user_for_pricing', AsyncMock(return_value=user))
    monkeypatch.setattr(PricingEngine, 'get_addon_discount_percent', lambda *args: 0)
    from app.utils import pricing_utils
    monkeypatch.setattr(pricing_utils, 'calculate_prorated_price', lambda *args: (250000, 30))
    with pytest.raises(HTTPException) as error:
        await servers.update_countries({'countries': ['a']}, user=user, db=AsyncMock(), subscription_id=None)
    assert error.value.status_code == 402
    assert error.value.detail == 'موجودی کافی نیست. مبلغ موردنیاز 2,500 تومان و موجودی شما 2,000 تومان است.'
