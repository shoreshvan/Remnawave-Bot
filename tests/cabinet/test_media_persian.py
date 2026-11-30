from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.cabinet.routes import media
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize(('kind', 'data', 'content_type', 'key'), [
    ('other', b'x', 'application/octet-stream', 'CABINET_MEDIA_UNSUPPORTED_TYPE'),
    ('document', b'', 'application/octet-stream', 'CABINET_MEDIA_FILE_EMPTY'),
    ('photo', b'x', 'text/plain', 'CABINET_MEDIA_INVALID_IMAGE_TYPE'),
    ('document', b'x', 'text/html', 'CABINET_MEDIA_FILE_TYPE_NOT_ALLOWED'),
])
async def test_upload_errors_are_persian(persian, kind, data, content_type, key):
    file = SimpleNamespace(read=AsyncMock(return_value=data), content_type=content_type, filename='file.txt')
    with pytest.raises(HTTPException) as exc:
        await media.upload_media(SimpleNamespace(), SimpleNamespace(language=None), file, kind)
    expected = persian.t(key)
    if key == 'CABINET_MEDIA_UNSUPPORTED_TYPE':
        expected = expected.format(allowed=', '.join(sorted(media.ALLOWED_MEDIA_TYPES)))
    assert exc.value.status_code == 400
    assert exc.value.detail == expected


@pytest.mark.asyncio
async def test_download_invalid_token_is_persian(persian):
    with pytest.raises(HTTPException) as exc:
        await media.download_media('invalid!', token='')
    assert exc.value.status_code == 404
    assert exc.value.detail == persian.t('CABINET_MEDIA_NOT_FOUND')


def test_missing_upload_destination_is_persian(persian, monkeypatch):
    monkeypatch.setattr(type(media.settings), 'get_admin_notifications_chat_id', lambda self: None)
    monkeypatch.setattr(type(media.settings), 'get_admin_ids', lambda self: [])
    with pytest.raises(HTTPException) as exc:
        media._resolve_target_chat_id('fa')
    assert exc.value.detail == persian.t('CABINET_MEDIA_NO_CHAT_CONFIGURED')


def test_media_api_documentation_is_persian():
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(media.router)
    spec = app.openapi()
    assert spec['paths']['/media/upload']['post']['summary'] == 'بارگذاری فایل تیکت'
    assert spec['paths']['/media/{file_id}']['get']['summary'] == 'دریافت فایل تیکت'
    assert spec['components']['schemas']['MediaUploadResponse']['description'] == 'نتیجه بارگذاری فایل تیکت.'
