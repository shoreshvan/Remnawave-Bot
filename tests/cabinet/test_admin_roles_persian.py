from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.cabinet.routes import admin_roles
from tests.fixtures.persian import persian  # noqa: F401


def test_invalid_permission_is_persian_and_preserves_token(persian):
    with pytest.raises(HTTPException) as exc:
        admin_roles._validate_permissions(['invalid:permission'], 'fa')
    assert exc.value.detail == persian.t('CABINET_ROLE_INVALID_PERMISSIONS').format(permissions='invalid:permission')


@pytest.mark.asyncio
async def test_missing_role_is_persian(persian, monkeypatch):
    monkeypatch.setattr(admin_roles.AdminRoleCRUD, 'get_by_id', AsyncMock(return_value=None))
    with pytest.raises(HTTPException) as exc:
        await admin_roles.list_role_users(1, SimpleNamespace(language=None), AsyncMock())
    assert exc.value.status_code == 404
    assert exc.value.detail == persian.t('CABINET_ROLE_NOT_FOUND')


@pytest.mark.asyncio
async def test_cannot_grant_missing_permission_is_persian(persian, monkeypatch):
    monkeypatch.setattr(admin_roles.UserRoleCRUD, 'get_user_permissions', AsyncMock(return_value=([], [], 1)))
    with pytest.raises(HTTPException) as exc:
        await admin_roles._ensure_can_grant(AsyncMock(), SimpleNamespace(id=1, language='fa'), 1, ['roles:edit'])
    assert exc.value.status_code == 403
    assert exc.value.detail == persian.t('CABINET_ROLE_CANNOT_GRANT_PERMISSIONS').format(permissions='roles:edit')


def test_role_api_documentation_is_persian():
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(admin_roles.router)
    spec = app.openapi()
    operation = spec['paths']['/admin/rbac/roles']['post']
    assert operation['summary'] == 'ایجاد نقش ادمین'
    assert operation['description'] == 'ایجاد نقش سفارشی با رعایت سطح دسترسی.'
    assert spec['components']['schemas']['RoleResponse']['description'] == 'نقش ادمین همراه با تعداد کاربران.'


@pytest.mark.asyncio
async def test_permission_registry_preserves_machine_tokens():
    result = await admin_roles.get_permission_registry(SimpleNamespace(language='fa'))
    assert {item.section: item.actions for item in result} == admin_roles.PERMISSION_REGISTRY
