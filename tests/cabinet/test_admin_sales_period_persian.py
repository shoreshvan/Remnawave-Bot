import pytest
from fastapi import HTTPException

from app.cabinet.routes import admin_sales_stats
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.parametrize(('start', 'end', 'key'), [
    ('invalid', '2026-01-01', 'CABINET_ADMIN_SALES_STATS_INVALID_START'),
    ('2026-01-01', 'invalid', 'CABINET_ADMIN_SALES_STATS_INVALID_END'),
    ('2026-02-01', '2026-01-01', 'CABINET_ADMIN_SALES_STATS_INVALID_RANGE'),
])
def test_invalid_sales_period_is_persian(persian, start, end, key):
    with pytest.raises(HTTPException) as exc:
        admin_sales_stats._parse_period(None, start, end, 'fa')
    assert exc.value.status_code == 400
    assert exc.value.detail == persian.t(key)


def test_sales_period_limit_preserves_days(persian):
    with pytest.raises(HTTPException) as exc:
        admin_sales_stats._parse_period(None, '2020-01-01', '2026-01-01', 'fa')
    assert exc.value.detail == persian.t('CABINET_ADMIN_SALES_STATS_RANGE_TOO_LONG').format(days=730)


def test_sales_api_documentation_is_persian():
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(admin_sales_stats.router)
    spec = app.openapi()
    operation = spec['paths']['/admin/stats/sales/subscriptions']['get']
    assert operation['summary'] == 'آمار فروش اشتراک'
    assert operation['description'] == 'نمایش فروش اشتراک به تفکیک تعرفه و دوره.'
    assert spec['components']['schemas']['SalesSummary']['description'] == 'آمار خلاصه برای کارت‌های فروش.'
