from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.cabinet.routes import admin_remnawave
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize(('endpoint', 'method', 'key'), [
    ('get_system_statistics', 'get_system_statistics', 'CABINET_ADMIN_REMNAWAVE_STATISTICS_FAILED'),
    ('get_recap', 'get_recap_statistics', 'CABINET_ADMIN_REMNAWAVE_RECAP_FAILED'),
    ('get_devices_stats', 'get_devices_statistics', 'CABINET_ADMIN_REMNAWAVE_DEVICE_STATS_FAILED'),
    ('get_top_consumers_route', 'get_top_consumers', 'CABINET_ADMIN_REMNAWAVE_TOP_CONSUMERS_FAILED'),
    ('get_health_route', 'get_health_statistics', 'CABINET_ADMIN_REMNAWAVE_HEALTH_FAILED'),
    ('get_subscription_requests_route', 'get_subscription_request_statistics', 'CABINET_ADMIN_REMNAWAVE_SUB_REQUEST_STATS_FAILED'),
])
async def test_panel_statistics_error_is_persian(persian, monkeypatch, endpoint, method, key):
    service = SimpleNamespace(is_configured=True)
    setattr(service, method, AsyncMock(return_value={'error': 'private upstream detail'}))
    monkeypatch.setattr(admin_remnawave, '_get_service', lambda *args: service)
    kwargs = {'admin': SimpleNamespace(language='fa')}
    if endpoint == 'get_top_consumers_route':
        kwargs.update(days=7, limit=10)
    with pytest.raises(HTTPException) as exc:
        await getattr(admin_remnawave, endpoint)(**kwargs)
    assert exc.value.status_code == 502
    assert exc.value.detail == persian.t(key)
    assert 'private upstream detail' not in exc.value.detail


@pytest.mark.asyncio
@pytest.mark.parametrize(('action', 'key'), [
    ('enable', 'CABINET_ADMIN_REMNAWAVE_NODE_ENABLED'),
    ('disable', 'CABINET_ADMIN_REMNAWAVE_NODE_DISABLED'),
    ('restart', 'CABINET_ADMIN_REMNAWAVE_NODE_RESTART_INITIATED'),
])
@pytest.mark.parametrize('success', [True, False])
async def test_node_action_result_is_persian(persian, monkeypatch, action, key, success):
    service = SimpleNamespace(is_configured=True, get_all_nodes=AsyncMock(return_value=[{'uuid': 'node'}]),
                              manage_node=AsyncMock(return_value=success))
    monkeypatch.setattr(admin_remnawave, '_get_service', lambda *args: service)
    admin = SimpleNamespace(language='fa', telegram_id=1)
    payload = admin_remnawave.NodeActionRequest(action=action)
    if success:
        result = await admin_remnawave.perform_node_action('node', payload, admin)
        assert result.message == persian.t(key)
    else:
        with pytest.raises(HTTPException) as exc:
            await admin_remnawave.perform_node_action('node', payload, admin)
        assert 'ناموفق' in exc.value.detail
        assert action not in exc.value.detail


@pytest.mark.asyncio
async def test_node_not_found_is_persian(persian, monkeypatch):
    service = SimpleNamespace(is_configured=True, get_node_details=AsyncMock(return_value=None))
    monkeypatch.setattr(admin_remnawave, '_get_service', lambda *args: service)
    with pytest.raises(HTTPException) as exc:
        await admin_remnawave.get_node_details('node', SimpleNamespace(language='fa'))
    assert exc.value.detail == persian.t('CABINET_ADMIN_REMNAWAVE_NODE_NOT_FOUND')


@pytest.mark.asyncio
@pytest.mark.parametrize(('success', 'key'), [
    (True, 'CABINET_ADMIN_REMNAWAVE_USERS_ADDED'),
    (False, 'CABINET_ADMIN_REMNAWAVE_USERS_ADD_FAILED'),
])
async def test_squad_action_result_is_persian(persian, monkeypatch, success, key):
    service = SimpleNamespace(is_configured=True, add_all_users_to_squad=AsyncMock(return_value=success))
    monkeypatch.setattr(admin_remnawave, '_get_service', lambda *args: service)
    payload = admin_remnawave.SquadActionRequest(action='add_all_users')
    result = await admin_remnawave.perform_squad_action('squad', payload, SimpleNamespace(language='fa', telegram_id=1))
    assert result.success is success
    assert result.message == persian.t(key)


@pytest.mark.asyncio
async def test_missing_squad_rename_name_is_persian(persian, monkeypatch):
    monkeypatch.setattr(admin_remnawave, '_get_service', lambda *args: SimpleNamespace(is_configured=True))
    payload = admin_remnawave.SquadActionRequest(action='rename')
    with pytest.raises(HTTPException) as exc:
        await admin_remnawave.perform_squad_action('squad', payload, SimpleNamespace(language=None))
    assert exc.value.detail == persian.t('CABINET_ADMIN_REMNAWAVE_RENAME_NAME_REQUIRED')


@pytest.mark.asyncio
@pytest.mark.parametrize(('response', 'key'), [
    ({'success': False, 'error': 'not_found', 'message': 'Сквады не найдены'}, 'CABINET_ADMIN_REMNAWAVE_SQUAD_NOT_FOUND'),
    ({'success': False, 'error': 'unexpected', 'message': 'private database error'}, 'CABINET_ADMIN_REMNAWAVE_MIGRATION_FAILED'),
    ({'success': True, 'updated': 2, 'total': 3}, 'CABINET_ADMIN_REMNAWAVE_MIGRATION_COMPLETED'),
])
async def test_squad_migration_result_is_persian(persian, monkeypatch, response, key):
    service = SimpleNamespace(is_configured=True, migrate_squad_users=AsyncMock(return_value=response))
    monkeypatch.setattr(admin_remnawave, '_get_service', lambda *args: service)
    monkeypatch.setattr(admin_remnawave, 'get_server_squad_by_uuid', AsyncMock(
        side_effect=[SimpleNamespace(squad_uuid='source'), SimpleNamespace(squad_uuid='target')]
    ))
    payload = admin_remnawave.MigrationRequest(source_uuid='source', target_uuid='target')
    result = await admin_remnawave.migrate_squad_users(payload, SimpleNamespace(language='fa', telegram_id=1), AsyncMock())
    assert result.message == persian.t(key)
    assert result.success is response['success']
    if result.success:
        assert result.data.updated == 2 and result.data.total == 3
    else:
        assert result.error == response['error']


@pytest.mark.asyncio
async def test_squad_migration_same_source_is_persian(persian, monkeypatch):
    monkeypatch.setattr(admin_remnawave, '_get_service', lambda *args: SimpleNamespace(is_configured=True))
    payload = admin_remnawave.MigrationRequest(source_uuid='same', target_uuid='same')
    with pytest.raises(HTTPException) as exc:
        await admin_remnawave.migrate_squad_users(payload, SimpleNamespace(language=None), AsyncMock())
    assert exc.value.detail == persian.t('CABINET_ADMIN_REMNAWAVE_MIGRATE_SAME_SQUAD')


@pytest.mark.asyncio
@pytest.mark.parametrize('errors', [0, 3])
async def test_sync_from_panel_reports_persian_result(persian, monkeypatch, errors):
    service = SimpleNamespace(is_configured=True, sync_users_from_panel=AsyncMock(return_value={'errors': errors}))
    monkeypatch.setattr(admin_remnawave, '_get_service', lambda *args: service)
    result = await admin_remnawave.sync_from_panel(SimpleNamespace(mode='all'),
                                                   SimpleNamespace(language='fa', telegram_id=1), AsyncMock())
    expected = (persian.t('CABINET_ADMIN_REMNAWAVE_SYNC_FROM_PANEL_ERRORS').format(errors=errors)
                if errors else persian.t('CABINET_ADMIN_REMNAWAVE_SYNC_FROM_PANEL_DONE'))
    assert result.message == expected
    assert result.success is (errors == 0)
    assert result.data['errors'] == errors


@pytest.mark.asyncio
async def test_auto_sync_unavailable_is_persian(persian, monkeypatch):
    monkeypatch.setattr(admin_remnawave, 'remnawave_sync_service', None)
    with pytest.raises(HTTPException) as exc:
        await admin_remnawave.get_auto_sync_status(SimpleNamespace(language=None))
    assert exc.value.detail == persian.t('CABINET_ADMIN_REMNAWAVE_AUTO_SYNC_UNAVAILABLE')


@pytest.mark.parametrize(('status_code', 'message', 'missing', 'key', 'expected_status'), [
    (404, 'Not found', True, 'CABINET_ADMIN_REMNAWAVE_GEOCHECK_JOB_NOT_FOUND', 404),
    (400, 'Node is offline', False, 'CABINET_ADMIN_REMNAWAVE_GEOCHECK_NODE_OFFLINE', 400),
    (400, 'private provider detail', False, 'CABINET_ADMIN_REMNAWAVE_GEOCHECK_REQUEST_FAILED', 400),
    (500, 'private provider detail', False, 'CABINET_ADMIN_REMNAWAVE_GEOCHECK_UPSTREAM_FAILED', 502),
])
def test_geocheck_errors_are_persian(persian, status_code, message, missing, key, expected_status):
    from app.external.remnawave_api import RemnaWaveAPIError

    error = admin_remnawave._geocheck_http_error(RemnaWaveAPIError(message, status_code),
                                                 missing_is_404=missing, language='fa')
    assert error.status_code == expected_status
    assert error.detail == persian.t(key)


@pytest.mark.asyncio
@pytest.mark.parametrize(('status', 'key'), [
    ('connected', 'CABINET_ADMIN_REMNAWAVE_CONNECTION_OK'),
    ('not_configured', 'CABINET_ADMIN_REMNAWAVE_API_NOT_CONFIGURED'),
    ('error', 'CABINET_ADMIN_REMNAWAVE_CONNECTION_FAILED'),
    ('unexpected', 'CABINET_ADMIN_REMNAWAVE_CONNECTION_UNKNOWN'),
])
async def test_panel_connection_status_is_persian(persian, monkeypatch, status, key):
    service = SimpleNamespace(is_configured=status != 'not_configured',
                              configuration_error='private configuration detail' if status == 'not_configured' else None,
                              test_api_connection=AsyncMock(return_value={'status': status, 'message': 'private error',
                                                                          'status_code': 503}))
    monkeypatch.setattr(admin_remnawave, '_get_service', lambda *args: service)
    result = await admin_remnawave.get_remnawave_status(SimpleNamespace(language='fa'))
    assert result.connection.status == status
    assert result.connection.status_code == 503
    assert result.connection.message == persian.t(key)
    if status == 'not_configured':
        assert result.configuration_error == persian.t('CABINET_ADMIN_REMNAWAVE_API_NOT_CONFIGURED')


@pytest.mark.parametrize(('error', 'key'), [
    ('REMNAWAVE_API_URL не настроен', 'ADMIN_PANEL_VALUE_URL_NOT_CONFIGURED'),
    ('REMNAWAVE_API_KEY не настроен', 'ADMIN_PANEL_VALUE_KEY_NOT_CONFIGURED'),
    ('unknown configuration issue', 'CABINET_ADMIN_REMNAWAVE_API_NOT_CONFIGURED'),
])
def test_panel_configuration_error_is_actionable_persian(persian, error, key):
    with pytest.raises(HTTPException) as exc:
        admin_remnawave._ensure_configured(SimpleNamespace(is_configured=False, configuration_error=error), 'fa')
    assert exc.value.detail == persian.t(key)
    assert exc.value.status_code == 503


def test_unavailable_panel_service_is_persian(persian, monkeypatch):
    monkeypatch.setattr(admin_remnawave, 'RemnaWaveService', None)
    with pytest.raises(HTTPException) as exc:
        admin_remnawave._get_service('fa')
    assert exc.value.detail == persian.t('CABINET_ADMIN_REMNAWAVE_SERVICE_UNAVAILABLE')
