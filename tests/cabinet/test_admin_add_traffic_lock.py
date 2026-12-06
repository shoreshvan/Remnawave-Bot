from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.cabinet.routes import admin_users
from app.services import cispay_recurrent_guard, traffic_purchase_service


@pytest.mark.asyncio
async def test_admin_topup_defers_lock_and_rechecks_before_grant(monkeypatch):
    subscription = SimpleNamespace(id=12, is_active=True, traffic_limit_gb=20)
    owner = SimpleNamespace(subscriptions=[subscription])
    monkeypatch.setattr(admin_users, 'get_user_by_id', AsyncMock(return_value=owner))
    events = []

    async def guard(db, *, user_id, subscription_id, lock_user=True):
        events.append(('guard', lock_user))
        if lock_user:
            raise ValueError('conflict')

    async def prepare(db, sub):
        events.append(('prepare', sub.id))
        return sub, object()

    grant = AsyncMock()
    monkeypatch.setattr(cispay_recurrent_guard, 'require_no_cispay', guard)
    monkeypatch.setattr(traffic_purchase_service, 'prepare_traffic_purchase', prepare)
    monkeypatch.setattr(traffic_purchase_service, 'add_subscription_traffic', grant)
    request = SimpleNamespace(action='add_traffic', subscription_id=None, traffic_gb=2)
    db = AsyncMock()
    with pytest.raises(HTTPException) as exc:
        await admin_users.update_user_subscription(1, request, SimpleNamespace(language='fa'), db)
    assert exc.value.status_code == 409
    assert events == [('guard', False), ('prepare', 12), ('guard', True)]
    grant.assert_not_awaited()
    db.rollback.assert_awaited_once()
