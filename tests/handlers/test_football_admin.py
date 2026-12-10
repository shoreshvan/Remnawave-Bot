from datetime import UTC, datetime, timedelta

import pytest

from app.handlers.admin.football import parse_create


def test_admin_create_parses_timezone_and_prize():
    start = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    match = parse_create(f' تیم الف | تیم ب | {start} | traffic | 5 | 2')
    assert match.home_team == 'تیم الف'
    assert (match.prize_type, match.prize_value, match.max_winners) == ('traffic', 5, 2)


def test_admin_create_rejects_bad_input():
    start = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    for text in ('broken', f'A | a | {start} | days | 1 | 1', f'A | B | {start} | days | 0 | 1'):
        with pytest.raises(ValueError):
            parse_create(text)
