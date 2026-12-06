from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.cabinet.routes import admin_wallet_campaigns as routes
from app.services.wallet_bonus import WalletCampaignConflict


def payload():
    return dict(name='زمستان', ends_at=datetime.now(UTC) + timedelta(days=1),
                minimum_toman=100000, percent=20, gateways=['atlaspay'])


@pytest.mark.parametrize(('field', 'value'), [
    ('gateways', []), ('gateways', ['invalid']), ('gateways', ['atlaspay', 'atlaspay']),
    ('percent', 101), ('minimum_toman', -1), ('ends_at', '2027-01-01T22:00:00'), ('name', ' '),
])
def test_invalid_campaign(field, value):
    with pytest.raises(ValidationError):
        routes.CampaignInput(**(payload() | {field: value}))


@pytest.mark.asyncio
async def test_conflict_returns_409(monkeypatch):
    create = AsyncMock(side_effect=WalletCampaignConflict('تداخل بازه'))
    monkeypatch.setattr(routes, 'create_wallet_campaign', create)
    with pytest.raises(HTTPException) as exc:
        await routes.create_campaign(routes.CampaignInput(**payload()), AsyncMock())
    assert exc.value.status_code == 409
