"""Authenticated football prediction API."""

from datetime import UTC, datetime, timedelta
from functools import lru_cache
import json
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cabinet.dependencies import get_cabinet_db, get_current_cabinet_user, require_permission
from app.database.models import FootballMatch, FootballPrediction, User
from app.config import settings
from app.services.football_predictions import (
    MatchOutcome, apply_days_reward, can_predict, save_prediction, settle_match, sync_applied_reward,
)

def require_football_enabled():
    if not settings.FOOTBALL_PREDICTIONS_ENABLED:
        raise HTTPException(status_code=404, detail='Football predictions disabled')


router = APIRouter(prefix='/football', tags=['Football predictions'], dependencies=[Depends(require_football_enabled)])


class AnnouncementRequest(BaseModel):
    destinations: set[Literal['channel', 'subscribers']] = Field(min_length=1)


class AlertPreference(BaseModel):
    enabled: bool


class MatchVisibilityRequest(BaseModel):
    visible: bool


@router.get('/alerts')
async def read_alerts(user: User = Depends(get_current_cabinet_user)):
    return {'enabled': user.football_alerts, 'available': user.telegram_id is not None}


@router.put('/alerts')
async def update_alerts(body: AlertPreference, user: User = Depends(get_current_cabinet_user),
                        db: AsyncSession = Depends(get_cabinet_db)):
    if user.telegram_id is None:
        raise HTTPException(409, 'Telegram account required')
    user.football_alerts = body.enabled
    await db.commit()
    return {'enabled': user.football_alerts}


@router.get('/admin/matches/{match_id}/announcement')
async def announcement_preview(match_id: int, admin: User = Depends(require_permission('settings:edit')),
                               db: AsyncSession = Depends(get_cabinet_db)):
    from app.services.football_announcements import preview
    match = await db.get(FootballMatch, match_id)
    if not match:
        raise HTTPException(404, 'Match not found')
    return await preview(db, match)


@router.post('/admin/matches/{match_id}/announcement')
async def announce(match_id: int, body: AnnouncementRequest, admin: User = Depends(require_permission('settings:edit')),
                   db: AsyncSession = Depends(get_cabinet_db)):
    from app.services.football_announcements import queue
    try:
        await queue(db, match_id, body.destinations)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {'queued': True}


class PredictionRequest(BaseModel):
    choice: str = Field(max_length=5)
    previous_choice: str | None = Field(default=None, max_length=5)


@lru_cache(maxsize=1)
def club_catalog():
    return json.loads((Path(__file__).parents[2] / 'services' / 'football_clubs.json').read_text(encoding='utf-8'))


@router.get('/admin/clubs')
async def available_clubs(admin: User = Depends(require_permission('settings:edit'))):
    return club_catalog()


class MatchPresentation(BaseModel):
    title: str | None = Field(default=None, max_length=256)
    home_badge: str | None = Field(default=None, max_length=256)
    away_badge: str | None = Field(default=None, max_length=256)

    @field_validator('home_badge', 'away_badge')
    @classmethod
    def valid_badge(cls, value):
        if value is None or value in club_catalog()['paths']:
            return value
        import re
        if re.fullmatch(r'flag:(?:[a-z]{2}|gb-(?:eng|sct|wls))', value):
            return value
        raise ValueError('Unknown team badge')


class MatchCreateRequest(MatchPresentation):
    home_team: str = Field(min_length=1, max_length=100)
    away_team: str = Field(min_length=1, max_length=100)
    starts_at: datetime
    prize_type: str
    prediction_mode: Literal['outcome', 'exact'] = 'outcome'
    gift_tariff_id: int | None = Field(default=None, gt=0)

    @model_validator(mode='after')
    def check_gift(self):
        if (self.prize_type == 'subscription') != (self.gift_tariff_id is not None):
            raise ValueError('Subscription prizes require a tariff')
        return self
    prize_value: int = Field(gt=0, le=10000)
    max_winners: int = Field(gt=0, le=10000)

    @field_validator('home_team', 'away_team')
    @classmethod
    def clean_team(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError('Team name is required')
        return value

    @field_validator('prize_type')
    @classmethod
    def validate_prize(cls, value: str) -> str:
        if value not in {'days', 'traffic', 'subscription'}:
            raise ValueError('Invalid prize type')
        return value

    @field_validator('starts_at')
    @classmethod
    def validate_start(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError('A timezone is required')
        if not can_predict(value, datetime.now(UTC)):
            raise ValueError('Start must be more than five minutes away')
        return value


class MatchResultRequest(BaseModel):
    home_goals: int = Field(ge=0, le=99, strict=True)
    away_goals: int = Field(ge=0, le=99, strict=True)


@router.post('/admin/matches', status_code=201)
async def create_match(
    body: MatchCreateRequest, admin: User = Depends(require_permission('settings:edit')),
    db: AsyncSession = Depends(get_cabinet_db),
):
    if body.home_team.casefold() == body.away_team.casefold():
        raise HTTPException(status_code=422, detail='Teams must differ')
    if body.gift_tariff_id is not None:
        from app.database.models import Tariff
        tariff = await db.get(Tariff, body.gift_tariff_id)
        if tariff is None or tariff.is_daily:
            raise HTTPException(status_code=422, detail='Select an existing non-daily gift tariff')
    match = FootballMatch(**body.model_dump(), status='open')
    db.add(match)
    await db.flush()
    match_id = match.id
    await db.commit()
    return {'id': match_id}


@router.patch('/admin/matches/{match_id}')
async def edit_match(match_id: int, body: MatchPresentation, admin: User = Depends(require_permission('settings:edit')),
                     db: AsyncSession = Depends(get_cabinet_db)):
    match = await db.scalar(select(FootballMatch).where(FootballMatch.id == match_id).with_for_update())
    if match is None or match.status != 'open':
        raise HTTPException(409, 'Match unavailable')
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(match, key, value)
    await db.commit()
    return {'status': 'open'}


@router.put('/admin/matches/{match_id}')
async def replace_match(match_id: int, body: MatchCreateRequest, admin: User = Depends(require_permission('settings:edit')),
                        db: AsyncSession = Depends(get_cabinet_db)):
    match = await db.scalar(select(FootballMatch).where(FootballMatch.id == match_id).with_for_update())
    if match is None or match.status != 'open' or match.entries_closed or not can_predict(match.starts_at, datetime.now(UTC)):
        raise HTTPException(409, 'Match unavailable')
    if await db.scalar(select(FootballPrediction.id).where(FootballPrediction.match_id == match_id).limit(1)):
        raise HTTPException(409, 'Match already has predictions')
    if body.home_team.casefold() == body.away_team.casefold():
        raise HTTPException(422, 'Teams must differ')
    if body.gift_tariff_id is not None:
        from app.database.models import Tariff
        tariff = await db.get(Tariff, body.gift_tariff_id)
        if tariff is None or tariff.is_daily:
            raise HTTPException(422, 'Invalid gift tariff')
    for key, value in body.model_dump().items():
        setattr(match, key, value)
    await db.commit()
    return {'status': 'open'}


@router.post('/admin/matches/{match_id}/close')
async def close_entries(match_id: int, admin: User = Depends(require_permission('settings:edit')),
                        db: AsyncSession = Depends(get_cabinet_db)):
    match = await db.scalar(select(FootballMatch).where(FootballMatch.id == match_id).with_for_update())
    if match is None or match.status != 'open':
        raise HTTPException(409, 'Match unavailable')
    match.entries_closed = True
    await db.commit()
    return {'entries_closed': True}


@router.delete('/admin/matches/{match_id}')
async def delete_match(match_id: int, admin: User = Depends(require_permission('settings:edit')),
                       db: AsyncSession = Depends(get_cabinet_db)):
    match = await db.scalar(select(FootballMatch).where(FootballMatch.id == match_id).with_for_update())
    if match is None:
        raise HTTPException(404, 'Match not found')
    if match.status == 'open':
        match.status = 'void'
    match.archived = True
    await db.commit()
    return {'archived': True, 'status': match.status}


@router.patch('/admin/matches/{match_id}/visibility')
async def set_match_visibility(
    match_id: int, body: MatchVisibilityRequest,
    admin: User = Depends(require_permission('settings:edit')),
    db: AsyncSession = Depends(get_cabinet_db),
):
    match = await db.scalar(select(FootballMatch).where(FootballMatch.id == match_id).with_for_update())
    if match is None:
        raise HTTPException(status_code=404, detail='Match not found')
    match.archived = not body.visible
    await db.commit()
    return {'visible': body.visible, 'archived': match.archived}


@router.post('/admin/matches/{match_id}/void')
async def void_match(
    match_id: int, admin: User = Depends(require_permission('settings:edit')),
    db: AsyncSession = Depends(get_cabinet_db),
):
    match = await db.scalar(select(FootballMatch).where(FootballMatch.id == match_id).with_for_update())
    if match is None:
        raise HTTPException(status_code=404, detail='Match not found')
    if match.status == 'drawn':
        # Older cabinet builds use this endpoint for the completed-match
        # archive action. Preserve the final score and winner records.
        match.archived = True
        await db.commit()
        return {'status': 'drawn', 'archived': True}
    if match.status == 'void':
        return {'status': 'void'}
    if match.status != 'open':
        raise HTTPException(status_code=409, detail='Match already settled')
    match.status = 'void'
    await db.commit()
    return {'status': 'void'}


@router.post('/admin/matches/{match_id}/result')
async def record_result(
    match_id: int, body: MatchResultRequest, admin: User = Depends(require_permission('settings:edit')),
    db: AsyncSession = Depends(get_cabinet_db),
):
    try:
        await settle_match(db, match_id, body.home_goals, body.away_goals)
        await db.commit()
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {'status': 'drawn', 'reward_status': 'pending'}


@router.get('/admin/matches/{match_id}/rewards')
async def list_rewards(
    match_id: int, admin: User = Depends(require_permission('settings:edit')),
    db: AsyncSession = Depends(get_cabinet_db),
):
    rows = (await db.execute(
        select(FootballPrediction, User)
        .join(User, User.id == FootballPrediction.user_id)
        .where(
            FootballPrediction.match_id == match_id, FootballPrediction.is_winner.is_(True)
        ).order_by(FootballPrediction.id)
    )).all()
    return [
        {
            'prediction_id': prediction.id,
            'user_id': prediction.user_id,
            'display_name': user.full_name,
            'username': user.username,
            'telegram_id': user.telegram_id,
            'choice': prediction.exact_score or prediction.choice,
            'reward_status': prediction.reward_status,
            'subscription_id': prediction.reward_subscription_id,
        }
        for prediction, user in rows
    ]


@router.post('/admin/rewards/{prediction_id}/apply-days')
async def apply_day_prize(
    prediction_id: int, admin: User = Depends(require_permission('settings:edit')),
    db: AsyncSession = Depends(get_cabinet_db),
):
    try:
        subscription_id = await apply_days_reward(db, prediction_id)
        await db.commit()
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {'subscription_id': subscription_id, 'status': 'applied'}


@router.post('/admin/rewards/{prediction_id}/sync')
async def sync_prize(prediction_id: int, admin: User = Depends(require_permission('settings:edit'))):
    from app.database.database import AsyncSessionLocal

    try:
        delivered = await sync_applied_reward(AsyncSessionLocal, prediction_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not delivered:
        raise HTTPException(status_code=503, detail='Panel synchronization failed; retry later')
    return {'status': 'delivered'}


@router.get('/matches')
async def list_matches(
    user: User = Depends(get_current_cabinet_user), db: AsyncSession = Depends(get_cabinet_db),
    match_id: int | None = None,
):
    query = (
        select(FootballMatch, FootballPrediction)
        .outerjoin(FootballPrediction, (FootballPrediction.match_id == FootballMatch.id) &
                   (FootballPrediction.user_id == user.id))
        .where(FootballMatch.archived.is_(False))
        .order_by(FootballMatch.starts_at.desc(), FootballMatch.id.desc())
        .limit(100)
    )
    if match_id is not None:
        query = query.where(FootballMatch.id == match_id)
    rows = (await db.execute(query)).all()
    participant_counts = dict((await db.execute(
        select(FootballPrediction.match_id, func.count(FootballPrediction.id))
        .where(FootballPrediction.match_id.in_([match.id for match, _ in rows]))
        .group_by(FootballPrediction.match_id)
    )).all()) if rows else {}
    winner_counts = dict((await db.execute(
        select(FootballPrediction.match_id, func.count(FootballPrediction.id))
        .where(
            FootballPrediction.match_id.in_([match.id for match, _ in rows]),
            FootballPrediction.is_winner.is_(True),
        )
        .group_by(FootballPrediction.match_id)
    )).all()) if rows else {}
    now = datetime.now(UTC)
    return [
        {
            'id': match.id, 'home_team': match.home_team, 'away_team': match.away_team,
            'title': match.title, 'home_badge': match.home_badge, 'away_badge': match.away_badge,
            'entries_closed': match.entries_closed,
            'archived': match.archived,
            'participant_count': participant_counts.get(match.id, 0),
            'winner_count': winner_counts.get(match.id, 0),
            'starts_at': match.starts_at, 'status': match.status, 'prize_type': match.prize_type,
            'prize_value': match.prize_value, 'max_winners': match.max_winners,
            'home_goals': match.home_goals, 'away_goals': match.away_goals,
            'prediction_mode': match.prediction_mode, 'gift_tariff_id': match.gift_tariff_id,
            'choice': (prediction.exact_score or prediction.choice) if prediction else None,
            'is_winner': prediction.is_winner if prediction and match.status == 'drawn' else None,
            'reward_status': prediction.reward_status if prediction and prediction.is_winner else None,
            'can_predict': match.status == 'open' and not match.entries_closed and can_predict(match.starts_at, now),
        }
        for match, prediction in rows
    ]


@router.get('/matches/page')
async def list_matches_page(
    user: User = Depends(get_current_cabinet_user), db: AsyncSession = Depends(get_cabinet_db),
    section: Literal['available', 'closed'] = 'available',
    q: str | None = Query(default=None, max_length=100),
    offset: int = Query(default=0, ge=0), limit: int = Query(default=10, ge=1, le=50),
):
    now = datetime.now(UTC)
    deadline = now + timedelta(minutes=5)
    conditions = [FootballMatch.archived.is_(False)]
    if section == 'available':
        conditions.extend((
            FootballMatch.status == 'open',
            FootballMatch.entries_closed.is_(False),
            FootballMatch.starts_at > deadline,
        ))
    else:
        conditions.append(or_(
            FootballMatch.status != 'open',
            FootballMatch.entries_closed.is_(True),
            FootballMatch.starts_at <= deadline,
        ))
    if q and q.strip():
        term = f'%{q.strip()}%'
        conditions.append(or_(
            FootballMatch.title.ilike(term),
            FootballMatch.home_team.ilike(term),
            FootballMatch.away_team.ilike(term),
        ))

    total = await db.scalar(select(func.count(FootballMatch.id)).where(*conditions)) or 0
    order = (FootballMatch.starts_at.asc(), FootballMatch.id.asc()) if section == 'available' else (
        FootballMatch.starts_at.desc(), FootballMatch.id.desc())
    matches = (await db.scalars(
        select(FootballMatch).where(*conditions).order_by(*order).offset(offset).limit(limit)
    )).all()
    participant_counts = dict((await db.execute(
        select(FootballPrediction.match_id, func.count(FootballPrediction.id))
        .where(FootballPrediction.match_id.in_([match.id for match in matches]))
        .group_by(FootballPrediction.match_id)
    )).all()) if matches else {}
    winner_counts = dict((await db.execute(
        select(FootballPrediction.match_id, func.count(FootballPrediction.id))
        .where(
            FootballPrediction.match_id.in_([match.id for match in matches]),
            FootballPrediction.is_winner.is_(True),
        )
        .group_by(FootballPrediction.match_id)
    )).all()) if matches else {}
    predictions = {}
    if matches:
        predictions = {
            prediction.match_id: prediction
            for prediction in (await db.scalars(select(FootballPrediction).where(
                FootballPrediction.user_id == user.id,
                FootballPrediction.match_id.in_([match.id for match in matches]),
            ))).all()
        }
    items = []
    for match in matches:
        prediction = predictions.get(match.id)
        items.append({
            'id': match.id, 'home_team': match.home_team, 'away_team': match.away_team,
            'title': match.title, 'home_badge': match.home_badge, 'away_badge': match.away_badge,
            'entries_closed': match.entries_closed, 'archived': match.archived,
            'participant_count': participant_counts.get(match.id, 0),
            'winner_count': winner_counts.get(match.id, 0),
            'starts_at': match.starts_at, 'status': match.status, 'prize_type': match.prize_type,
            'prize_value': match.prize_value, 'max_winners': match.max_winners,
            'home_goals': match.home_goals, 'away_goals': match.away_goals,
            'prediction_mode': match.prediction_mode, 'gift_tariff_id': match.gift_tariff_id,
            'choice': (prediction.exact_score or prediction.choice) if prediction else None,
            'is_winner': prediction.is_winner if prediction and match.status == 'drawn' else None,
            'reward_status': prediction.reward_status if prediction and prediction.is_winner else None,
            'can_predict': match.status == 'open' and not match.entries_closed and can_predict(match.starts_at, now),
        })
    return {
        'items': items, 'total': total, 'offset': offset, 'limit': limit,
        'has_more': offset + len(items) < total,
    }


@router.get('/matches/{match_id}/winners')
async def list_public_match_winners(
    match_id: int,
    user: User = Depends(get_current_cabinet_user),
    db: AsyncSession = Depends(get_cabinet_db),
):
    match = await db.get(FootballMatch, match_id)
    if match is None or match.archived:
        raise HTTPException(status_code=404, detail='Match not found')
    if match.status != 'drawn':
        return {'items': [], 'total': 0}

    rows = (await db.execute(
        select(FootballPrediction.id, User.full_name)
        .join(User, User.id == FootballPrediction.user_id)
        .where(
            FootballPrediction.match_id == match_id,
            FootballPrediction.is_winner.is_(True),
        )
        .order_by(FootballPrediction.id)
    )).all()
    items = [
        {'display_name': (full_name or '').strip() or 'کاربر برنده'}
        for _, full_name in rows
    ]
    return {'items': items, 'total': len(items)}


@router.get('/admin/matches/list')
@router.get('/admin/matches')
async def admin_matches(admin: User = Depends(require_permission('settings:edit')),
                        db: AsyncSession = Depends(get_cabinet_db)):
    matches = (await db.scalars(select(FootballMatch).order_by(
        FootballMatch.starts_at.desc(), FootballMatch.id.desc()).limit(200))).all()
    participant_counts = dict((await db.execute(
        select(FootballPrediction.match_id, func.count(FootballPrediction.id))
        .where(FootballPrediction.match_id.in_([match.id for match in matches]))
        .group_by(FootballPrediction.match_id)
    )).all()) if matches else {}
    winner_counts = dict((await db.execute(
        select(FootballPrediction.match_id, func.count(FootballPrediction.id))
        .where(
            FootballPrediction.match_id.in_([match.id for match in matches]),
            FootballPrediction.is_winner.is_(True),
        )
        .group_by(FootballPrediction.match_id)
    )).all()) if matches else {}
    now = datetime.now(UTC)
    return [{
        'id': match.id, 'home_team': match.home_team, 'away_team': match.away_team,
        'title': match.title, 'home_badge': match.home_badge, 'away_badge': match.away_badge,
        'entries_closed': match.entries_closed, 'archived': match.archived,
        'participant_count': participant_counts.get(match.id, 0),
        'winner_count': winner_counts.get(match.id, 0),
        'starts_at': match.starts_at, 'status': match.status, 'prize_type': match.prize_type,
        'prize_value': match.prize_value, 'max_winners': match.max_winners,
        'home_goals': match.home_goals, 'away_goals': match.away_goals,
        'prediction_mode': match.prediction_mode, 'gift_tariff_id': match.gift_tariff_id,
        'choice': None, 'is_winner': None, 'reward_status': None,
        'can_predict': match.status == 'open' and not match.entries_closed and
                       not match.archived and can_predict(match.starts_at, now),
    } for match in matches]


@router.get('/admin/matches/page')
async def admin_matches_page(
    admin: User = Depends(require_permission('settings:edit')),
    db: AsyncSession = Depends(get_cabinet_db),
    state: Literal['all', 'open', 'closed', 'drawn', 'void', 'archived'] = 'all',
    q: str | None = Query(default=None, max_length=100),
    offset: int = Query(default=0, ge=0), limit: int = Query(default=10, ge=1, le=50),
):
    now = datetime.now(UTC)
    conditions = []
    if state == 'open':
        conditions.extend((
            FootballMatch.status == 'open', FootballMatch.archived.is_(False),
            FootballMatch.entries_closed.is_(False),
            FootballMatch.starts_at > now + timedelta(minutes=5),
        ))
    elif state == 'closed':
        conditions.extend((
            FootballMatch.status == 'open', FootballMatch.archived.is_(False),
            or_(
                FootballMatch.entries_closed.is_(True),
                FootballMatch.starts_at <= now + timedelta(minutes=5),
            ),
        ))
    elif state == 'drawn':
        conditions.extend((FootballMatch.status == 'drawn', FootballMatch.archived.is_(False)))
    elif state == 'void':
        conditions.extend((FootballMatch.status == 'void', FootballMatch.archived.is_(False)))
    elif state == 'archived':
        conditions.append(FootballMatch.archived.is_(True))
    if q and q.strip():
        term = f'%{q.strip()}%'
        conditions.append(or_(
            FootballMatch.title.ilike(term),
            FootballMatch.home_team.ilike(term),
            FootballMatch.away_team.ilike(term),
        ))

    total = await db.scalar(select(func.count(FootballMatch.id)).where(*conditions)) or 0
    order = (FootballMatch.starts_at.asc(), FootballMatch.id.asc()) if state == 'open' else (
        FootballMatch.starts_at.desc(), FootballMatch.id.desc())
    matches = (await db.scalars(
        select(FootballMatch).where(*conditions).order_by(*order).offset(offset).limit(limit)
    )).all()
    participant_counts = dict((await db.execute(
        select(FootballPrediction.match_id, func.count(FootballPrediction.id))
        .where(FootballPrediction.match_id.in_([match.id for match in matches]))
        .group_by(FootballPrediction.match_id)
    )).all()) if matches else {}
    winner_counts = dict((await db.execute(
        select(FootballPrediction.match_id, func.count(FootballPrediction.id))
        .where(
            FootballPrediction.match_id.in_([match.id for match in matches]),
            FootballPrediction.is_winner.is_(True),
        )
        .group_by(FootballPrediction.match_id)
    )).all()) if matches else {}
    items = [{
        'id': match.id, 'home_team': match.home_team, 'away_team': match.away_team,
        'title': match.title, 'home_badge': match.home_badge, 'away_badge': match.away_badge,
        'entries_closed': match.entries_closed, 'archived': match.archived,
        'participant_count': participant_counts.get(match.id, 0),
        'winner_count': winner_counts.get(match.id, 0),
        'starts_at': match.starts_at, 'status': match.status, 'prize_type': match.prize_type,
        'prize_value': match.prize_value, 'max_winners': match.max_winners,
        'home_goals': match.home_goals, 'away_goals': match.away_goals,
        'prediction_mode': match.prediction_mode, 'gift_tariff_id': match.gift_tariff_id,
        'choice': None, 'is_winner': None, 'reward_status': None,
        'can_predict': match.status == 'open' and not match.entries_closed and
                       not match.archived and can_predict(match.starts_at, now),
    } for match in matches]
    return {
        'items': items, 'total': total, 'offset': offset, 'limit': limit,
        'has_more': offset + len(items) < total,
    }


@router.delete('/matches/{match_id}/prediction')
async def withdraw(match_id: int, user: User = Depends(get_current_cabinet_user),
                   db: AsyncSession = Depends(get_cabinet_db)):
    from app.services.football_predictions import withdraw_prediction
    try:
        await withdraw_prediction(db, match_id, user.id)
        await db.commit()
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(409, str(exc)) from exc
    return {'withdrawn': True}


@router.put('/matches/{match_id}/prediction')
async def submit_prediction(
    match_id: int, body: PredictionRequest, user: User = Depends(get_current_cabinet_user),
    db: AsyncSession = Depends(get_cabinet_db),
):
    try:
        prediction = await save_prediction(db, match_id, user.id, body.choice,
                                           editing=body.previous_choice is not None, previous_choice=body.previous_choice)
        choice = prediction.exact_score or prediction.choice
        await db.commit()
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {'match_id': match_id, 'choice': choice}
