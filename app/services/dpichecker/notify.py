"""Текст админ-уведомления о прогоне монитора DPI//CHECKER (HTML для Telegram)."""

from __future__ import annotations

from html import escape
from typing import Any

from app.localization.texts import get_texts


COUNTRIES = frozenset({'russia', 'china', 'iran', 'turkmenistan'})
MAX_RESOURCES_IN_TEXT = 10
PLACEHOLDER_CABINET = 'example.com'


def _cabinet_link(cabinet_url: str | None) -> str | None:
    if not cabinet_url or PLACEHOLDER_CABINET in cabinet_url:
        return None
    return f'{cabinet_url.rstrip("/")}/admin/dpichecker?tab=monitors'


def monitor_run_text(action: Any, monitor: dict[str, Any], view: dict[str, Any], *, cabinet_url: str | None) -> str:
    fails = int(monitor.get('consecutive_fails') or 0)
    healthy = fails == 0
    head = '🟢' if healthy else '🔴'
    texts = get_texts('fa')
    location = str(monitor.get('location') or view.get('location') or '')
    country_key = location.upper() if location in COUNTRIES else 'UNKNOWN'
    country = texts.t('DPICHECKER_MONITOR_COUNTRY_' + country_key, '')
    lines = [
        texts.t('DPICHECKER_MONITOR_TITLE', '').format(head=head, label=escape(action.label or '')),
        texts.t('DPICHECKER_MONITOR_LOCATION', '').format(country=escape(country)),
    ]
    for res in view.get('resources', [])[:MAX_RESOURCES_IN_TEXT]:
        mark = '✅' if res['total'] and res['ok_count'] == res['total'] else ('❌' if res['ok_count'] == 0 else '⚠️')
        lines.append(texts.t('DPICHECKER_MONITOR_RESOURCE', '').format(
            mark=mark, name=escape(res['name']), ok_count=res['ok_count'], total=res['total']
        ))
    hidden = len(view.get('resources', [])) - MAX_RESOURCES_IN_TEXT
    if hidden > 0:
        lines.append(texts.t('DPICHECKER_MONITOR_HIDDEN', '').format(count=hidden))
    if not healthy:
        lines.append(texts.t('DPICHECKER_MONITOR_FAILURES', '').format(count=fails))
    link = _cabinet_link(cabinet_url)
    if link:
        lines.append(texts.t('DPICHECKER_MONITOR_LINK', '').format(url=escape(link, quote=True)))
    return '\n'.join(lines)
