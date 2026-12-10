"""Authenticated football prediction API."""

from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select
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


class PredictionRequest(BaseModel):
    choice: str = Field(max_length=5)


class MatchCreateRequest(BaseModel):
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


@router.post('/admin/matches/{match_id}/void')
async def void_match(
    match_id: int, admin: User = Depends(require_permission('settings:edit')),
    db: AsyncSession = Depends(get_cabinet_db),
):
    match = await db.scalar(select(FootballMatch).where(FootballMatch.id == match_id).with_for_update())
    if match is None:
        raise HTTPException(status_code=404, detail='Match not found')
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
    match_id: int, admin: User = Depends(require_permission('settings:read')),
    db: AsyncSession = Depends(get_cabinet_db),
):
    predictions = (await db.scalars(
        select(FootballPrediction).where(
            FootballPrediction.match_id == match_id, FootballPrediction.is_winner.is_(True)
        ).order_by(FootballPrediction.id)
    )).all()
    return [
        {'prediction_id': p.id, 'user_id': p.user_id, 'reward_status': p.reward_status,
         'subscription_id': p.reward_subscription_id}
        for p in predictions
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
    user: User = Depends(get_current_cabinet_user), db: AsyncSession = Depends(get_cabinet_db)
):
    rows = (await db.execute(
        select(FootballMatch, FootballPrediction)
        .outerjoin(FootballPrediction, (FootballPrediction.match_id == FootballMatch.id) &
                   (FootballPrediction.user_id == user.id))
        .order_by(FootballMatch.starts_at.desc(), FootballMatch.id.desc())
        .limit(100)
    )).all()
    now = datetime.now(UTC)
    return [
        {
            'id': match.id, 'home_team': match.home_team, 'away_team': match.away_team,
            'starts_at': match.starts_at, 'status': match.status, 'prize_type': match.prize_type,
            'prize_value': match.prize_value, 'max_winners': match.max_winners,
            'home_goals': match.home_goals, 'away_goals': match.away_goals,
            'prediction_mode': match.prediction_mode, 'gift_tariff_id': match.gift_tariff_id,
            'choice': (prediction.exact_score or prediction.choice) if prediction else None,
            'is_winner': prediction.is_winner if prediction and match.status == 'drawn' else None,
            'reward_status': prediction.reward_status if prediction and prediction.is_winner else None,
            'can_predict': match.status == 'open' and can_predict(match.starts_at, now),
        }
        for match, prediction in rows
    ]


@router.put('/matches/{match_id}/prediction')
async def submit_prediction(
    match_id: int, body: PredictionRequest, user: User = Depends(get_current_cabinet_user),
    db: AsyncSession = Depends(get_cabinet_db),
):
    try:
        prediction = await save_prediction(db, match_id, user.id, body.choice)
        choice = prediction.exact_score or prediction.choice
        await db.commit()
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {'match_id': match_id, 'choice': choice}
