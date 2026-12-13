from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.cabinet.routes.football import MatchCreateRequest, create_match, delete_match, void_match


def match_data(**changes):
    data = {
        'home_team': ' تیم الف ', 'away_team': 'تیم ب',
        'starts_at': datetime.now(UTC) + timedelta(hours=2),
        'prize_type': 'days', 'prize_value': 1, 'max_winners': 2,
    }
    return data | changes


def test_create_validation():
    assert MatchCreateRequest(**match_data()).home_team == 'تیم الف'
    for data in (
        match_data(home_team='  '), match_data(prize_type='money'), match_data(prize_value=0),
        match_data(starts_at=datetime.now()), match_data(starts_at=datetime.now(UTC)),
    ):
        with pytest.raises(ValidationError):
            MatchCreateRequest(**data)


@pytest.mark.asyncio
async def test_same_team_rejected():
    body = MatchCreateRequest(**match_data(home_team='A', away_team='a'))
    with pytest.raises(HTTPException) as error:
        await create_match(body, SimpleNamespace(), AsyncMock())
    assert error.value.status_code == 422


@pytest.mark.asyncio
async def test_admin_can_archive_open_and_drawn_matches():
    match = SimpleNamespace(status='open', archived=False)
    db = AsyncMock()
    db.scalar.return_value = match
    assert await void_match(1, SimpleNamespace(), db) == {'status': 'void'}
    assert match.status == 'void'
    db.commit.assert_awaited_once()
    assert match.archived is False
    match.status = 'drawn'
    match.archived = False
    assert await delete_match(1, SimpleNamespace(), db) == {'archived': True, 'status': 'drawn'}
    assert match.status == 'drawn' and match.archived is True
