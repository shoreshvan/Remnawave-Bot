from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.cabinet.routes import auth, info
from app.handlers import start
from app.services import legal_consent_service as consent


@pytest.mark.asyncio
async def test_registration_rules_require_persian_document(monkeypatch):
    from app.database.crud import rules

    lookup = AsyncMock(return_value=None)
    monkeypatch.setattr(rules, 'get_rules_by_language', lookup)
    assert await start._rules_for_telegram('fa', AsyncMock()) == ''
    lookup.assert_awaited_once()
    lookup.return_value = SimpleNamespace(content='<p>قوانین فارسی</p>')
    assert 'قوانین فارسی' in await start._rules_for_telegram('fa', AsyncMock())


@pytest.mark.asyncio
@pytest.mark.parametrize('document', [consent.PUBLIC_OFFER, consent.PRIVACY_POLICY])
async def test_missing_persian_legal_document_blocks_consent(monkeypatch, document):
    monkeypatch.setattr(consent.settings, 'DEFAULT_LANGUAGE', 'ru')
    monkeypatch.setattr(consent.settings, 'PUBLIC_OFFER_DISPLAY_MODE', 'both')
    monkeypatch.setattr(consent.settings, 'PRIVACY_POLICY_DISPLAY_MODE', 'both')
    service = consent.PublicOfferService if document == consent.PUBLIC_OFFER else consent.PrivacyPolicyService
    method = 'get_offer' if document == consent.PUBLIC_OFFER else 'get_policy'
    lookup = AsyncMock(side_effect=lambda db, language, fallback: SimpleNamespace(content='Русский') if language == 'ru' else None)
    monkeypatch.setattr(service, method, lookup)
    with pytest.raises(consent.PersianLegalDocumentUnavailable):
        await consent._document_is_available(AsyncMock(), document, 'fa')
    assert all(call.kwargs['fallback'] is False for call in lookup.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize('route', ['auth', 'info'])
async def test_missing_translation_returns_persian_error(monkeypatch, route):
    monkeypatch.setattr(consent, 'get_requirement', AsyncMock(side_effect=consent.PersianLegalDocumentUnavailable(consent.PUBLIC_OFFER)))
    with pytest.raises(HTTPException) as exc:
        if route == 'auth':
            await auth._require_legal_consent(AsyncMock(), accepted=[], language='fa')
        else:
            await info.get_legal_consent_config(language='fa', db=AsyncMock())
    assert exc.value.status_code == 503
    assert 'فارسی' in exc.value.detail['message']
