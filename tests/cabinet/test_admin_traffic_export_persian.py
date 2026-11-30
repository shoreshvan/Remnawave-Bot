import csv
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.cabinet.routes import admin_traffic
from tests.fixtures.persian import persian  # noqa: F401


def test_invalid_traffic_period_is_persian(persian):
    with pytest.raises(HTTPException) as exc:
        admin_traffic._validate_period(2, 'fa')
    assert exc.value.status_code == 400
    assert exc.value.detail == persian.t('CABINET_TRAFFIC_INVALID_PERIOD').format(periods='1, 3, 7, 14, 30')


def test_traffic_export_headers_and_status_are_persian(persian):
    row = {'User ID': 7, 'Full Name': 'نام کاربر', 'Total Spent (RUB)': '2000.25',
           'Status': 'active', 'Risk Level': 'high', 'سرور اروپا (bytes)': 1024}
    result = admin_traffic._localize_traffic_csv_row(row, persian)
    assert result == {'شناسه کاربر': 7, 'نام کامل': 'نام کاربر', 'مجموع هزینه (تومان)': '2000.25',
                      'وضعیت اشتراک': 'فعال', 'سطح خطر': 'بالا', 'سرور اروپا (بایت)': 1024}


@pytest.mark.asyncio
async def test_export_sends_persian_csv_and_toman_amount(persian, monkeypatch):
    monkeypatch.setattr(admin_traffic, '_load_user_map', AsyncMock(return_value={1: object()}))
    monkeypatch.setattr(admin_traffic, '_aggregate_traffic', AsyncMock(return_value=({}, [])))
    enrichment = SimpleNamespace(devices_connected=1, total_spent_kopeks=200025,
                                 subscription_start_date=None, subscription_end_date=None, last_node_name=None)
    monkeypatch.setattr(admin_traffic, '_build_enrichment', AsyncMock(return_value=({1: enrichment}, False)))
    item = SimpleNamespace(user_id=1, telegram_id=99, username='user', email=None, full_name='کاربر',
                           tariff_name='طرح', subscription_status='active', traffic_limit_gb=10, device_limit=2,
                           node_traffic={}, total_bytes=0)
    monkeypatch.setattr(admin_traffic, '_build_traffic_items', lambda *args, **kwargs: [item])
    bot = AsyncMock()
    bot.__aenter__.return_value = bot
    monkeypatch.setattr(admin_traffic, 'create_bot', lambda: bot)
    request = admin_traffic.ExportCsvRequest(period=7)
    await admin_traffic.export_traffic_csv(request, SimpleNamespace(telegram_id=1, language='fa'), AsyncMock())
    args = bot.send_document.await_args.kwargs
    assert '۷ روز' in args['caption'] or '7 روز' in args['caption']
    rows = list(csv.DictReader(io.StringIO(args['document'].data.decode('utf-8-sig'))))
    assert rows[0]['مجموع هزینه (تومان)'] == '2000.25'
    assert rows[0]['وضعیت اشتراک'] == 'فعال'
