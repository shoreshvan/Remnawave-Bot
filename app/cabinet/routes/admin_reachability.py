"""Роуты раздела BSCHEKER (bschekbot) в кабинете: тонкий слой над фасадом.

Валидация — pydantic, права — ``reachability:read`` на чтение и ``reachability:run``
на всё, что тратит деньги или меняет данные; исключения домена переводятся в HTTP
в одном месте (:func:`_http`).
"""

from __future__ import annotations

from typing import Any, Literal
import re

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import ReachabilityBatch, ReachabilityJob, User
from app.external.bschek_api import BschekAPIError, BschekGatewayError
from app.localization.texts import get_texts
from app.services.permission_service import PermissionService
from app.services.reachability.batches import BatchPreview, batch_done_targets
from app.services.reachability.geo_catalog import MAX_CITIES_LIMIT, names_from_catalog
from app.services.reachability.geo_result import DISTRICT_NAMES, ISP_NAMES, name_rows
from app.services.reachability.jobs import JobNotCancellable
from app.services.reachability.pricing import CostLimitExceeded
from app.services.reachability.requests import RequestBuildError
from app.services.reachability.resolver import HostView, NodeView, SubscriptionConfigs, TargetResolutionError
from app.services.reachability.service import (
    JobNotFound,
    PanelUnavailable,
    PreviewResult,
    ReachabilityBusy,
    ReachabilityDisabled,
    ReachabilityService,
    ReachabilityUnhealthy,
    reachability_service,
)
from app.services.reachability.targets import Target, TargetValidationError
from app.services.reachability.units import SelectorError

from ..dependencies import get_cabinet_db, require_permission
from ..schemas.reachability import (
    BatchCreateRequest,
    BatchJobOut,
    BatchListResponse,
    BatchOut,
    BatchPreviewResponse,
    ConfigOut,
    GeoCatalogResponse,
    GeoCityOut,
    GeoDistrictOut,
    GeoIspOut,
    GeoPreviewOut,
    GeoRecheckRequest,
    GeoRegionOut,
    HostsResponse,
    HostTargetOut,
    JobCreateRequest,
    JobListResponse,
    JobOut,
    NodesResponse,
    NodeTargetOut,
    ParsedConfigOut,
    ParsedInputResponse,
    ParseInputRequest,
    PrefOut,
    PrefUpdateRequest,
    PreviewResponse,
    RejectedOut,
    SkippedOut,
    SourceOut,
    StatusResponse,
    SubscriptionConfigsResponse,
    SummaryResponse,
    TargetOut,
    UnitOut,
    UnitsResponse,
)


logger = structlog.get_logger(__name__)
router = APIRouter(prefix='/admin/reachability', tags=['Cabinet Admin Reachability'])

BAD_REQUEST_ERRORS = (
    SelectorError,
    TargetValidationError,
    TargetResolutionError,
    RequestBuildError,
    CostLimitExceeded,
    ValueError,
)
REJECTED_PREVIEW_LENGTH = 60
# Сервис отверг именно наш запрос: лимиты, деньги, тариф, занятость, частота — статус и текст его.
REQUEST_REFUSED_STATUSES = frozenset({400, 402, 403, 409, 429})


def _service() -> ReachabilityService:
    return reachability_service


def _reachability_text(key: str, **values: Any) -> str:
    return get_texts('fa').t('REACHABILITY_ERROR_' + key, '').format(**values)


def _provider_error(exc: BschekAPIError) -> str:
    keys = {
        'insufficient_credits': 'INSUFFICIENT_CREDITS', 'tier_too_low': 'TIER_TOO_LOW',
        'paid_only': 'PAID_ONLY', 'api_not_available': 'API_UNAVAILABLE',
        'port_not_allowed': 'PORT_NOT_ALLOWED', 'heavy_requires_domain': 'HEAVY_DOMAIN',
        'no_nodes': 'NO_CITIES', 'too_many_active': 'TOO_MANY_ACTIVE',
        'maintenance': 'MAINTENANCE', 'catalog_unavailable': 'CATALOG_UNAVAILABLE',
        'not_running': 'NOT_RUNNING', 'cannot_cancel': 'CANNOT_CANCEL',
        'unknown_city': 'UNKNOWN_CITY', 'unknown_region': 'UNKNOWN_REGION',
        'unknown_district': 'UNKNOWN_DISTRICT', 'unknown_isp': 'UNKNOWN_ISP',
        'subscription_error': 'SUBSCRIPTION_ERROR', 'resolve_failed': 'SUBSCRIPTION_ERROR',
        'too_many_targets': 'TOO_MANY_TARGETS',
    }
    if exc.code == 'too_many_nodes':
        limit = (exc.details or {}).get('suggested_city_limit')
        return _reachability_text('TOO_MANY_NODES_LIMIT', limit=limit) if isinstance(limit, int) else _reachability_text('TOO_MANY_NODES')
    if exc.code == 'rate_limited':
        return _reachability_text('RATE_LIMIT_WAIT', seconds=int(exc.retry_after)) if exc.retry_after else _reachability_text('RATE_LIMIT')
    return _reachability_text(keys.get(exc.code, 'PROVIDER_REJECTED'))


def _validation_error(exc: Exception) -> str:
    if isinstance(exc, CostLimitExceeded):
        return _reachability_text('COST_LIMIT', cost=exc.cost_kopeks, limit=exc.limit_kopeks)
    message = str(exc)
    if isinstance(exc, SelectorError):
        if message.startswith('Неизвестные симки: '):
            values = message.removeprefix('Неизвестные симки: ').removesuffix(' — обновите список')
            return _reachability_text('SELECTOR_UNKNOWN', values=values)
        return _reachability_text('SELECTOR_INVALID')
    if isinstance(exc, TargetValidationError):
        if 'Порт' in message or 'порт' in message:
            return _reachability_text('PORT_INVALID')
        if '/24' in message or 'подсеть' in message:
            return _reachability_text('SUBNET_INVALID')
        return _reachability_text('TARGET_INVALID')
    if isinstance(exc, TargetResolutionError):
        if 'подписк' in message.lower():
            return _reachability_text('SUBSCRIPTION_SOURCE_INVALID')
        return _reachability_text('TARGET_NOT_FOUND')
    if 'Такого города в отчёте нет' in message:
        return _reachability_text('CITY_NOT_IN_REPORT')
    if 'ни одной пробы' in message:
        return _reachability_text('SELECT_PROBE')
    if 'SNI' in message:
        return _reachability_text('SNI_INVALID')
    if 'подсети' in message or 'подсеть' in message:
        return _reachability_text('SUBNET_INVALID')
    if 'город' in message.lower() or 'регион' in message.lower() or 'округ' in message.lower():
        return _reachability_text('GEO_SELECTION_INVALID')
    if 'конфиг' in message.lower() or 'VLESS' in message:
        return _reachability_text('CONFIG_INVALID')
    if 'целе' in message.lower() or 'целей' in message.lower():
        return _reachability_text('TARGETS_INVALID')
    return _reachability_text('INVALID_REQUEST')


def _http(exc: Exception) -> HTTPException:
    """Translate failures without returning raw service diagnostics."""
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, PanelUnavailable):
        logger.warning('Reachability panel unavailable', error=exc.reason)
        return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, _reachability_text('PANEL_UNAVAILABLE'))
    if isinstance(exc, ReachabilityDisabled):
        reason = exc.reason
        key = 'MISSING_API_KEY' if 'BSCHEK_API_KEY' in reason else 'MISSING_REFERENCE' if 'BSCHEK_REFERENCE_SUBSCRIPTION' in reason else 'DISABLED'
        return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, _reachability_text(key))
    if isinstance(exc, ReachabilityUnhealthy):
        return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, _reachability_text('UNHEALTHY', until=f'{exc.until:%H:%M}'))
    if isinstance(exc, ReachabilityBusy):
        job = exc.job
        kind = {'vless': 'VLESS', 'probe': 'اتصال', 'scan': 'اسکن', 'geo': 'GEO'}.get(job.kind, 'بررسی')
        return HTTPException(status.HTTP_409_CONFLICT, _reachability_text('BUSY', job_id=job.id, user_id=job.started_by_user_id, kind=kind))
    if isinstance(exc, JobNotCancellable):
        key = 'NOT_YET_SUBMITTED' if 'ещё не отправлена' in str(exc) else 'NOT_CANCELLABLE'
        return HTTPException(status.HTTP_409_CONFLICT, _reachability_text(key))
    if isinstance(exc, JobNotFound):
        return HTTPException(status.HTTP_404_NOT_FOUND, _reachability_text('JOB_NOT_FOUND'))
    if isinstance(exc, BAD_REQUEST_ERRORS):
        return HTTPException(status.HTTP_400_BAD_REQUEST, _validation_error(exc))
    if isinstance(exc, BschekGatewayError):
        return HTTPException(status.HTTP_502_BAD_GATEWAY, _reachability_text('GATEWAY'))
    if isinstance(exc, BschekAPIError):
        logger.warning('Reachability service request failed', code=exc.code, error=exc.message)
        http_status = exc.status if exc.status in REQUEST_REFUSED_STATUSES else status.HTTP_502_BAD_GATEWAY
        return HTTPException(http_status, _provider_error(exc))
    logger.error('Неожиданная ошибка раздела reachability', error=str(exc), error_type=type(exc).__name__)
    return HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, _reachability_text('INTERNAL'))


# ============ Сборка ответов ============


def _target_out(target: dict[str, Any] | Target) -> TargetOut:
    data = target.as_dict() if isinstance(target, Target) else dict(target)
    return TargetOut(**{key: value for key, value in data.items() if key in TargetOut.model_fields})


_WARNINGS = {
    'Цена GEO — резерв: спишется факт по трафику, разница вернётся': 'GEO_RESERVE',
    'Под фильтр Белого списка не попала ни одна симка': 'NO_UNITS',
    'У хостов под Белый список без SNI-пробы вердикт ненадёжен: Reality даёт ложный blocked': 'SNI_UNRELIABLE',
    'Трафика не было, резерв возвращён': 'GEO_REFUNDED',
    'Прогон оборван на стороне сервиса, он закроет его сам — итог придёт с опросом': 'GEO_CANCEL_PENDING',
    'Повтор прерван перезапуском бота — итог не получен': 'RECHECK_INTERRUPTED',
    'Сервис BSCHEKER не отвечает — повтор не удался': 'RECHECK_GATEWAY',
    'Сервис не вернул идентификатор прогона': 'RECHECK_NO_ID',
    'Прогон пропал на стороне сервиса': 'JOB_VANISHED',
    'На балансе bschekbot не хватает кредитов на резерв этой проверки': 'INSUFFICIENT_CREDITS',
    'Эта проверка недоступна на текущем тарифе bschekbot: GEO открыт с тарифа Bronze': 'TIER_TOO_LOW',
    'Сервис на обслуживании — повторяем позже': 'MAINTENANCE',
    'Справочник городов сервиса недоступен, повторите позже': 'CATALOG_UNAVAILABLE',
}


def _display_warning(message: str) -> str:
    key = _WARNINGS.get(message)
    if key:
        return _reachability_text(key)
    if match := re.match(r'Сервис не отдал итог повтора за (\d+) мин — прогон (\d+)', message):
        return _reachability_text('RECHECK_TIMEOUT', minutes=match[1], run_id=match[2])
    return _reachability_text('WARNING_UNKNOWN')


def _display_note(message: str | None) -> str | None:
    if not message:
        return message
    exact = {
        'Подписка истекла': 'SUB_EXPIRED',
        'Подписка отключена в панели': 'SUB_DISABLED',
        'Трафик подписки исчерпан': 'SUB_TRAFFIC_EXHAUSTED',
        'По этому адресу страница, а не подписка': 'SUB_URL_IS_PAGE',
        'В подписке нет ни одного сервера': 'SUB_EMPTY',
        'В подписке нет пригодных конфигов': 'SUB_NO_CONFIGS',
        'Эталонная подписка не задана (BSCHEK_REFERENCE_SUBSCRIPTION)': 'MISSING_REFERENCE',
        'Подписка не ответила за отведённое время': 'SUB_TIMEOUT',
        'Ответ подписки слишком велик': 'SUB_RESPONSE_TOO_LARGE',
        'Подписка загружается только по http(s)-адресу': 'SUB_URL_SCHEME',
        'Адрес подписки не должен содержать логин и пароль': 'SUB_URL_CREDENTIALS',
        'В адресе подписки нет публичного хоста': 'SUB_PUBLIC_HOST',
    }
    if message in exact:
        return _reachability_text(exact[message])
    if match := re.fullmatch(r'Подписка истекла (\d{2}\.\d{2}\.\d{4})', message):
        return _reachability_text('SUB_EXPIRED_DATE', date=match[1])
    if match := re.fullmatch(r'Трафик подписки исчерпан: ([\d.]+) из ([\d.]+) ГБ', message):
        return _reachability_text('SUB_TRAFFIC_EXHAUSTED_AMOUNT', used=match[1], total=match[2])
    if match := re.fullmatch(r'Подписка ответила HTTP (\d{3})', message):
        return _reachability_text('SUB_HTTP_ERROR', status=match[1])
    if message.startswith('Панель отдала вместо серверов заглушку: '):
        preview = message.removeprefix('Панель отдала вместо серверов заглушку: ')
        suffix = ' — даже на запрос с привязкой устройства: похоже, у подписки исчерпан лимит устройств или панель не пускает наше приложение'
        device_retry = preview.endswith(suffix)
        if device_retry:
            preview = preview[:-len(suffix)]
        result = _reachability_text('SUB_STUBS', remarks=preview)
        return result + (' ' + _reachability_text('SUB_DEVICE_RETRY') if device_retry else '')
    if 'служебный адрес' in message or 'служебная подсеть' in message:
        return _reachability_text('SUB_PUBLIC_HOST')
    return _reachability_text('SUB_LOAD_FAILED')


def _display_job_error(code: str | None, message: str | None, result: dict | None = None) -> str | None:
    if not message:
        return message
    if code == 'probe_stalled':
        trace = (result or {}).get('retrieve') or {}
        request_id = trace.get('request_id') or '—'
        return _reachability_text('PROBE_STALLED', request_id=request_id)
    if code in {'not_found', 'internal_error', 'unexpected_response', 'no_dpi_on', 'cost_limit_exceeded', 'geo_error'}:
        key = {'not_found': 'JOB_VANISHED', 'internal_error': 'INTERNAL', 'unexpected_response': 'BAD_RESPONSE',
               'no_dpi_on': 'NO_UNITS', 'cost_limit_exceeded': 'COST_STOPPED', 'geo_error': 'JOB_FAILED'}[code]
        return _reachability_text(key)
    if code:
        return _provider_error(BschekAPIError(code=code, message=''))
    return _reachability_text('JOB_FAILED')


_DISTRICT_LABELS = {
    'ЦФО': 'ناحیه مرکزی', 'СЗФО': 'ناحیه شمال غرب', 'ЮФО': 'ناحیه جنوبی',
    'СКФО': 'ناحیه قفقاز شمالی', 'ПФО': 'ناحیه ولگا', 'УФО': 'ناحیه اورال',
    'СФО': 'ناحیه سیبری', 'ДФО': 'ناحیه خاور دور',
}


def _display_scope_label(label: str) -> str:
    fixed = {
        'сайты': 'سایت‌ها', 'туннель': 'تونل', 'туннель и сайты': 'تونل و سایت‌ها',
        'мобильный': 'اینترنت همراه', 'проводной': 'اینترنت ثابت', 'вся РФ': 'تمام روسیه',
        'все провайдеры': 'همه اپراتورها', 'МТС': 'MTS', 'Билайн': 'Beeline',
        'МегаФон': 'MegaFon', 'Ростелеком': 'Rostelecom',
    }
    parts = []
    for part in label.split(' · '):
        if part in fixed:
            parts.append(fixed[part])
        elif part.startswith('округ '):
            district = part.removeprefix('округ ')
            parts.append(_DISTRICT_LABELS.get(district, _reachability_text('GEO_DISTRICT', value=district)))
        elif part.startswith('регион '):
            parts.append(_reachability_text('GEO_REGION', value=part.removeprefix('регион ')))
        elif match := re.fullmatch(r'(\d+) город(?:а|ов)?', part):
            parts.append(_reachability_text('GEO_CITY_COUNT', count=match[1]))
        elif match := re.fullmatch(r'до (\d+) городов', part):
            parts.append(_reachability_text('GEO_CITY_LIMIT', count=match[1]))
        else:
            parts.append(part)
    return ' · '.join(parts)


def _display_conclusion(value: Any) -> Any:
    if not isinstance(value, dict) or not value.get('text'):
        return value
    key = 'GEO_CONCLUSION_MIXED' if value.get('code') == 'mixed' else 'GEO_CONCLUSION_DETAILS'
    return {**value, 'text': _reachability_text(key)}


def _display_job_result(result: Any) -> Any:
    if not isinstance(result, dict):
        return result
    output = dict(result)
    if isinstance(output.get('geo'), dict) and isinstance(output['geo'].get('scope_label'), str):
        output['geo'] = {**output['geo'], 'scope_label': _display_scope_label(output['geo']['scope_label'])}
    for key in ('summary', 'status'):
        if isinstance(output.get(key), dict) and output[key].get('conclusion'):
            output[key] = {**output[key], 'conclusion': _display_conclusion(output[key]['conclusion'])}
    if isinstance(output.get('note'), str):
        output['note'] = _display_warning(output['note'])
    if isinstance(output.get('rechecks'), dict):
        output['rechecks'] = {
            key: {**entry, 'error': _display_warning(entry['error'])} if isinstance(entry, dict) and entry.get('error') else entry
            for key, entry in output['rechecks'].items()
        }
    return output


_JOB_DERIVED = ('targets', 'probes', 'sni_hosts', 'batch_id')


def _job_out(job: Any) -> JobOut:
    """Цели задачи — как TargetOut (без raw_link); пробы и SNI-имена — из тела запроса к API."""
    data = {name: getattr(job, name) for name in JobOut.model_fields if name not in _JOB_DERIVED}
    data['error_message'] = _display_job_error(data.get('error_code'), data.get('error_message'), data.get('result'))
    data['result'] = _display_job_result(data.get('result'))
    request = getattr(job, 'request', None)
    request = request if isinstance(request, dict) else {}
    probes = request.get('probes')
    return JobOut(
        **data,
        targets=[_target_out(target) for target in job.targets or []],
        probes=dict(probes) if isinstance(probes, dict) else None,
        sni_hosts=[str(name) for name in (request.get('sni_hosts') or [])],
        batch_id=getattr(job, 'batch_id', None),
    )


async def _name_geo_regions(job_out: JobOut) -> JobOut:
    """Строки GEO получают регион и город словами из кэша справочника; без сервиса остаются токены.

    Обходчик подписывает строки при записи, но старые задачи в базе лежат токенами, а справочник
    мог быть недоступен в момент прогона — поэтому имена дописываются и при чтении.
    """
    if job_out.kind != 'geo' or not job_out.result or not job_out.result.get('rows'):
        return job_out
    names = await _service().geo_names()
    if not names:
        return job_out
    rows = name_rows(job_out.result['rows'], names)
    return job_out.model_copy(update={'result': {**job_out.result, 'rows': rows}})


async def _job_out_named(job: Any) -> JobOut:
    return await _name_geo_regions(_job_out(job))


def _geo_district_out(item: Any) -> GeoDistrictOut:
    """Округ из справочника: объект `{code, name}` или голый код — тогда имя из своей таблицы."""
    if isinstance(item, dict):
        return GeoDistrictOut(code=str(item.get('code') or ''), name=str(item.get('name') or ''))
    code = str(item)
    return GeoDistrictOut(code=code, name=DISTRICT_NAMES.get(code.lower(), code.upper()))


def _geo_district_named(item: Any) -> GeoDistrictOut:
    out = _geo_district_out(item)
    return (
        out if out.name else GeoDistrictOut(code=out.code, name=DISTRICT_NAMES.get(out.code.lower(), out.code.upper()))
    )


def _geo_regions_out(data: dict, cities: list[GeoCityOut]) -> list[GeoRegionOut]:
    """Регионы из `regions[]` сервиса, если у них есть имена; иначе — из строк городов, где имена есть всегда."""
    named = names_from_catalog({'regions': data.get('regions') or []})['regions']
    if named:
        return [
            GeoRegionOut(token=token, name=info['name'], district=info['district']) for token, info in named.items()
        ]
    seen: dict[str, GeoRegionOut] = {}
    for city in cities:
        if city.region and city.region_ru and city.region not in seen:
            seen[city.region] = GeoRegionOut(token=city.region, name=city.region_ru, district=city.district)
    return sorted(seen.values(), key=lambda region: region.name)


ISP_TOKEN_KEYS = ('token', 'isp', 'code', 'id')
ISP_NAME_KEYS = ('name', 'isp_ru', 'name_ru', 'title')
ISP_COUNT_KEYS = ('cities', 'count', 'n', 'n_cities')


def _isp_title(token: str) -> str:
    return ISP_NAMES.get(token) or token.replace('_', ' ').title()


def _geo_isps_out(data: dict, cities: list[GeoCityOut]) -> list[GeoIspOut]:
    """Провайдеры из списка сервиса (ключи терпимы к переименованию); нет списка — счёт по городам."""
    raw = next((data.get(key) for key in ('isps', 'providers', 'operators') if data.get(key)), None) or []
    isps = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        token = next((str(item[key]) for key in ISP_TOKEN_KEYS if item.get(key)), '')
        if not token:
            continue
        name = next((str(item[key]) for key in ISP_NAME_KEYS if item.get(key)), '') or _isp_title(token)
        count = next((item[key] for key in ISP_COUNT_KEYS if isinstance(item.get(key), int | float)), 0)
        isps.append(GeoIspOut(token=token, name=name, cities=int(count)))
    if isps:
        return isps
    counts: dict[str, int] = {}
    for city in cities:
        for token in city.isps:
            counts[token] = counts.get(token, 0) + 1
    return [
        GeoIspOut(token=token, name=_isp_title(token), cities=count)
        for token, count in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))
    ]


def _geo_catalog_out(data: dict, *, include_cities: bool = True) -> GeoCatalogResponse:
    """Ответ справочника для кабинета; города прилагаются только когда их просили (иначе это тысячи строк)."""
    city_keys = ('region', 'region_ru', 'district', 'city', 'city_ru', 'isps')
    cities = [
        GeoCityOut(**{key: c.get(key) for key in city_keys if c.get(key) is not None})
        for c in data.get('cities') or []
        if isinstance(c, dict)
    ]
    return GeoCatalogResponse(
        networks=[str(item) for item in data.get('networks') or []],
        districts=[_geo_district_named(item) for item in data.get('districts') or []],
        regions=_geo_regions_out(data, cities),
        isps=_geo_isps_out(data, cities),
        cities=cities if include_cities else [],
        cities_total=data.get('cities_total') if include_cities else None,
        cities_truncated=bool(data.get('cities_truncated')) if include_cities else False,
    )


def _batch_job_out(job: ReachabilityJob | Any) -> BatchJobOut:
    result = job.result if isinstance(job.result, dict) else {}
    return BatchJobOut(
        id=job.id,
        status=job.status,
        phase=job.phase,
        target_keys=[str(target.get('target_key') or '') for target in job.targets or []],
        cost_kopeks=job.cost_kopeks,
        partial=result.get('partial'),
    )


def _batch_out(batch: ReachabilityBatch | Any) -> BatchOut:
    jobs = list(batch.jobs)
    return BatchOut(
        id=batch.id,
        status=batch.status,
        phase=batch.phase,
        scope=dict(batch.scope or {}),
        total_targets=batch.total_targets,
        done_targets=batch_done_targets(jobs),
        estimated_kopeks=batch.estimated_kopeks,
        cost_kopeks=batch.cost_kopeks,
        error_message=_display_job_error(None, batch.error_message),
        created_at=batch.created_at,
        started_at=batch.started_at,
        finished_at=batch.finished_at,
        jobs=[_batch_job_out(job) for job in jobs],
    )


def _batch_preview_out(preview: BatchPreview | Any) -> BatchPreviewResponse:
    return BatchPreviewResponse(
        targets=[_target_out(target) for target in preview.targets],
        units_resolved=list(preview.units_resolved),
        chunks=len(preview.chunks),
        cost_kopeks=preview.cost_kopeks,
        estimated_minutes=preview.estimated_minutes,
        warnings=[_display_warning(warning) for warning in preview.warnings],
        balance_kopeks=preview.balance_kopeks,
    )


def _host_out(view: HostView) -> HostTargetOut:
    return HostTargetOut(
        uuid=view.host.uuid,
        remark=view.host.remark,
        address=view.host.address,
        port=view.host.port,
        sni=view.target.sni,
        is_disabled=view.host.is_disabled,
        # 3.4.3: у хоста массив тегов; кабинету отдаём одну строку-подпись.
        tag=', '.join(view.host.tags) or None,
        purpose=view.target.purpose,
        purpose_guessed=view.purpose_guessed,
        excluded=view.excluded,
        node_uuids=view.node_uuids,
        target_key=view.target.target_key,
    )


def _node_out(view: NodeView) -> NodeTargetOut:
    return NodeTargetOut(
        uuid=view.node.uuid,
        name=view.node.name,
        address=view.node.address,
        is_connected=view.node.is_connected,
        is_disabled=view.node.is_disabled,
        host_uuids=view.host_uuids,
        target_key=view.target.target_key,
    )


def _config_out(index: int, target: Target) -> ConfigOut:
    protocol = (target.raw_link or '').split('://', 1)[0] or None
    return ConfigOut(
        index=int(target.ref.get('index', index)),
        protocol=protocol,
        label=target.label,
        address=target.address,
        port=target.port,
        sni=target.sni,
        target_key=target.target_key,
        purpose=target.purpose,
    )


def _rejected_preview(raw: str) -> str:
    """Обрезок без учётных данных: всё до «@» отбрасывается, остаток режется."""
    return raw.rsplit('@', maxsplit=1)[-1][:REJECTED_PREVIEW_LENGTH]


def _configs_out(configs: SubscriptionConfigs) -> SubscriptionConfigsResponse:
    return SubscriptionConfigsResponse(
        short_uuid=configs.short_uuid,
        configs=[_config_out(index, target) for index, target in enumerate(configs.configs)],
        rejected=[_rejected_out(item) for item in configs.rejected],
        note=_display_note(configs.note),
    )


def _rejected_out(item) -> RejectedOut:
    return RejectedOut(reason=item.reason, preview=_rejected_preview(item.raw), detail=_display_note(getattr(item, 'detail', None)))


def _preview_out(preview: PreviewResult) -> PreviewResponse:
    return PreviewResponse(
        kind=preview.kind,
        targets=[_target_out(target) for target in preview.targets],
        units_resolved=preview.units_resolved,
        skipped=SkippedOut(**preview.skipped),
        cost_kopeks=preview.cost_kopeks,
        estimate_is_exact=preview.estimate_is_exact,
        warnings=[_display_warning(warning) for warning in preview.warnings],
        balance_kopeks=preview.balance_kopeks,
        geo=GeoPreviewOut(**preview.geo) if preview.geo else None,
    )


def _csv(value: str | None) -> list[str] | None:
    items = [item.strip() for item in (value or '').split(',') if item.strip()]
    return items or None


async def _audit(
    db: AsyncSession,
    admin: User,
    action: str,
    job: Any,
    details: dict | None = None,
    *,
    resource_type: str = 'reachability_job',
) -> None:
    await PermissionService.log_action(
        db,
        user_id=admin.id,
        action=action,
        resource_type=resource_type,
        resource_id=str(job.id),
        details=details,
    )
    await db.commit()


# ============ Статус, симки, цели ============


@router.get('/status', response_model=StatusResponse)
async def get_status(
    admin: User = Depends(require_permission('reachability:read')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> StatusResponse:
    try:
        data = dict(await _service().status(db))
        if data.get('health_message'):
            data['health_message'] = _reachability_text('SERVICE_UNHEALTHY')
        if data.get('reference') and data['reference'].get('error'):
            data['reference'] = {**data['reference'], 'error': _display_note(data['reference']['error'])}
        return StatusResponse(**data)
    except Exception as exc:
        raise _http(exc) from exc


@router.get('/units', response_model=UnitsResponse)
async def get_units(
    dpi: str | None = Query(default=None),
    operator: str | None = Query(default=None, description=get_texts('fa').t('REACHABILITY_QUERY_OPERATORS')),
    region: str | None = Query(default=None, description=get_texts('fa').t('REACHABILITY_QUERY_REGIONS')),
    admin: User = Depends(require_permission('reachability:read')),
) -> UnitsResponse:
    try:
        units = await _service().units(dpi=dpi, operator=_csv(operator), region=_csv(region))
    except Exception as exc:
        raise _http(exc) from exc
    return UnitsResponse(units=[UnitOut(**unit.as_dict()) for unit in units])


@router.get('/targets/hosts', response_model=HostsResponse)
async def get_hosts(
    include_disabled: bool = Query(default=False),
    admin: User = Depends(require_permission('reachability:read')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> HostsResponse:
    try:
        views = await _service().hosts(db, include_disabled=include_disabled)
    except Exception as exc:
        raise _http(exc) from exc
    return HostsResponse(items=[_host_out(view) for view in views])


@router.get('/targets/nodes', response_model=NodesResponse)
async def get_nodes(
    admin: User = Depends(require_permission('reachability:read')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> NodesResponse:
    try:
        views = await _service().nodes(db)
    except Exception as exc:
        raise _http(exc) from exc
    return NodesResponse(items=[_node_out(view) for view in views])


@router.get('/targets/subscription', response_model=SubscriptionConfigsResponse)
async def get_subscription_configs(
    short_uuid: str | None = Query(default=None, max_length=255),
    user_id: int | None = Query(default=None, ge=1),
    admin: User = Depends(require_permission('reachability:read')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> SubscriptionConfigsResponse:
    try:
        configs = await _service().subscription_configs(db, short_uuid=short_uuid, user_id=user_id)
    except Exception as exc:
        raise _http(exc) from exc
    return _configs_out(configs)


@router.post('/targets/parse', response_model=ParsedInputResponse)
async def parse_input(
    body: ParseInputRequest,
    admin: User = Depends(require_permission('reachability:read')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> ParsedInputResponse:
    """Поле «Конфиг или подписка»: ссылки, URL подписок, base64 → конфиги с готовыми целями."""
    try:
        parsed = await _service().parse_input(db, body.raw_input)
    except Exception as exc:
        raise _http(exc) from exc
    return ParsedInputResponse(
        configs=[
            ParsedConfigOut(**_config_out(index, item.target).model_dump(), target=item.target_in)
            for index, item in enumerate(parsed.configs)
        ],
        rejected=[_rejected_out(item) for item in parsed.rejected],
        sources=[
            SourceOut(**{
                **source,
                'label': _reachability_text('SOURCE_LINKS')
                if source.get('kind') == 'links' and source.get('label') == 'ссылки' else source.get('label'),
                'note': _display_note(source.get('note')),
            })
            for source in parsed.sources
        ],
    )


@router.put('/targets/prefs', response_model=PrefOut)
async def update_pref(
    body: PrefUpdateRequest,
    admin: User = Depends(require_permission('reachability:run')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> PrefOut:
    try:
        pref = await _service().update_pref(
            db,
            target_kind=body.target_kind,
            target_ref=body.target_ref,
            purpose=body.purpose,
            excluded=body.excluded,
            note=body.note,
            admin_id=admin.id,
        )
    except Exception as exc:
        raise _http(exc) from exc
    return PrefOut.model_validate(pref, from_attributes=True)


# ============ Задачи ============


@router.post('/jobs/preview', response_model=PreviewResponse)
async def preview_job(
    body: JobCreateRequest,
    admin: User = Depends(require_permission('reachability:read')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> PreviewResponse:
    try:
        preview = await _service().preview(db, body.model_dump())
    except Exception as exc:
        raise _http(exc) from exc
    return _preview_out(preview)


@router.post('/jobs', response_model=JobOut, status_code=status.HTTP_201_CREATED)
async def create_job(
    body: JobCreateRequest,
    admin: User = Depends(require_permission('reachability:run')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> JobOut:
    try:
        job = await _service().create_job(db, body.model_dump(), admin.id)
    except Exception as exc:
        raise _http(exc) from exc
    details = {
        'kind': job.kind,
        'units': job.units_resolved,
        'targets': [target.get('target_key') for target in job.targets or []],
        'estimated_kopeks': job.estimated_kopeks,
    }
    await _audit(db, admin, 'reachability_job_create', job, details)
    return await _job_out_named(job)


@router.get('/jobs', response_model=JobListResponse)
async def list_jobs(
    kind: str | None = Query(default=None, max_length=16),
    job_status: str | None = Query(default=None, alias='status', max_length=16),
    target_key: str | None = Query(default=None, max_length=255),
    user_id: int | None = Query(default=None, ge=1),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    admin: User = Depends(require_permission('reachability:read')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> JobListResponse:
    try:
        items, total = await _service().list_jobs(
            db, kind=kind, status=job_status, target_key=target_key, user_id=user_id, offset=offset, limit=limit
        )
    except Exception as exc:
        raise _http(exc) from exc
    named = [await _job_out_named(job) for job in items]
    return JobListResponse(items=named, total=total, offset=offset, limit=limit)


@router.get('/jobs/{job_id}', response_model=JobOut)
async def get_job(
    job_id: int,
    admin: User = Depends(require_permission('reachability:read')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> JobOut:
    try:
        job = await _service().get_job(db, job_id)
    except Exception as exc:
        raise _http(exc) from exc
    return await _job_out_named(job)


@router.post('/jobs/{job_id}/cancel', response_model=JobOut)
async def cancel_job(
    job_id: int,
    admin: User = Depends(require_permission('reachability:run')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> JobOut:
    try:
        job = await _service().cancel_job(db, job_id)
    except Exception as exc:
        raise _http(exc) from exc
    await _audit(db, admin, 'reachability_job_cancel', job)
    return await _job_out_named(job)


@router.get('/geo/catalog', response_model=GeoCatalogResponse)
async def geo_catalog(
    network: Literal['res', 'mob'] = Query(default='res'),
    q: str | None = Query(default=None, max_length=64),
    isp: str | None = Query(default=None, max_length=64),
    region: str | None = Query(default=None, max_length=64),
    district: str | None = Query(default=None, max_length=8),
    cities_limit: int | None = Query(default=None, ge=1, le=5000),
    admin: User = Depends(require_permission('reachability:read')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> GeoCatalogResponse:
    """Справочник GEO: округа, регионы, провайдеры; города — по фильтру или поиску.

    Без фильтра у сервиса просятся все города (это тот же запрос, из которого строятся имена
    строк прогона, он в кэше): из них выводятся регионы и провайдеры, если сервис прислал
    свои списки без имён, а сами города в ответ не кладутся.
    """
    wants_cities = any((q, isp, region, district, cities_limit))
    try:
        data = await _service().geo_catalog(
            network=network,
            q=q,
            isp=isp,
            region=region,
            district=district,
            cities_limit=cities_limit if wants_cities else MAX_CITIES_LIMIT,
        )
    except Exception as exc:
        raise _http(exc) from exc
    return _geo_catalog_out(data, include_cities=wants_cities)


@router.post('/jobs/{job_id}/geo/recheck', response_model=JobOut, status_code=status.HTTP_202_ACCEPTED)
async def recheck_geo_city(
    job_id: int,
    body: GeoRecheckRequest,
    admin: User = Depends(require_permission('reachability:run')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> JobOut:
    """Повтор одного проваленного города из отчёта GEO: «тот же IP» или «сменить IP».

    Новой задачи нет: в ответе тот же отчёт с записью идущего повтора в ``result.rechecks``,
    итог ляжет в его же строки.
    """
    try:
        job = await _service().recheck_geo(
            db,
            job_id,
            {'region': body.region, 'city': body.city, 'req_isp': body.req_isp},
            admin.id,
            same_exit=body.same_exit,
        )
    except Exception as exc:
        raise _http(exc) from exc
    key = f'{body.region}|{body.city}|{body.req_isp or ""}'
    entry = ((job.result or {}).get('rechecks') or {}).get(key) or {}
    details = {
        'kind': job.kind,
        'city': f'{body.region}|{body.city}',
        'same_exit': body.same_exit,
        'reserve_kopeks': entry.get('reserve_kopeks'),
    }
    await _audit(db, admin, 'reachability_geo_recheck', job, details)
    return await _job_out_named(job)


# ============ Пачка проверок ============


@router.post('/batches/preview', response_model=BatchPreviewResponse)
async def preview_batch(
    body: BatchCreateRequest,
    admin: User = Depends(require_permission('reachability:read')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> BatchPreviewResponse:
    try:
        preview = await _service().preview_batch(db, body.model_dump())
    except Exception as exc:
        raise _http(exc) from exc
    return _batch_preview_out(preview)


@router.post('/batches', response_model=BatchOut, status_code=status.HTTP_201_CREATED)
async def create_batch(
    body: BatchCreateRequest,
    admin: User = Depends(require_permission('reachability:run')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> BatchOut:
    try:
        batch = await _service().create_batch(db, body.model_dump(), admin.id)
    except Exception as exc:
        raise _http(exc) from exc
    details = {
        'scope': (batch.scope or {}).get('kind'),
        'targets': batch.total_targets,
        'estimated_kopeks': batch.estimated_kopeks,
    }
    await _audit(db, admin, 'reachability_batch_create', batch, details, resource_type='reachability_batch')
    return _batch_out(batch)


@router.get('/batches', response_model=BatchListResponse)
async def list_batches(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    admin: User = Depends(require_permission('reachability:read')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> BatchListResponse:
    try:
        items, total = await _service().list_batches(db, offset=offset, limit=limit)
    except Exception as exc:
        raise _http(exc) from exc
    return BatchListResponse(items=[_batch_out(batch) for batch in items], total=total, offset=offset, limit=limit)


@router.get('/batches/{batch_id}', response_model=BatchOut)
async def get_batch(
    batch_id: int,
    admin: User = Depends(require_permission('reachability:read')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> BatchOut:
    try:
        return _batch_out(await _service().get_batch(db, batch_id))
    except Exception as exc:
        raise _http(exc) from exc


@router.post('/batches/{batch_id}/cancel', response_model=BatchOut)
async def cancel_batch(
    batch_id: int,
    admin: User = Depends(require_permission('reachability:run')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> BatchOut:
    try:
        batch = await _service().cancel_batch(db, batch_id)
    except Exception as exc:
        raise _http(exc) from exc
    await _audit(db, admin, 'reachability_batch_cancel', batch, resource_type='reachability_batch')
    return _batch_out(batch)


@router.get('/summary/hosts', response_model=SummaryResponse)
async def get_summary(
    dpi: str = Query(default='on', pattern='^(on|off|any)$'),
    admin: User = Depends(require_permission('reachability:read')),
    db: AsyncSession = Depends(get_cabinet_db),
) -> SummaryResponse:
    try:
        data = dict(await _service().summary(db, dpi=dpi))
        if data.get('panel_error'):
            data['panel_error'] = _reachability_text('PANEL_UNAVAILABLE')
        return SummaryResponse(**data)
    except Exception as exc:
        raise _http(exc) from exc
