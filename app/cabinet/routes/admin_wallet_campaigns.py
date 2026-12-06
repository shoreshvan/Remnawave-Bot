from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import AwareDatetime, BaseModel, Field, StringConstraints, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cabinet.dependencies import get_cabinet_db, require_permission
from app.database.models import WalletBonusCampaign
from app.services.wallet_bonus import GATEWAYS, WalletCampaignConflict, create_wallet_campaign, delete_wallet_campaign


router = APIRouter(prefix='/admin/wallet-bonus-campaigns', tags=['Cabinet Admin Campaigns'])


class CampaignInput(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    starts_at: AwareDatetime | None = None
    ends_at: AwareDatetime
    minimum_toman: int = Field(strict=True, ge=0, le=(2**63 - 1) // 100)
    percent: int = Field(strict=True, ge=1, le=100)
    gateways: list[str] = Field(min_length=1, max_length=4)

    @field_validator('name')
    @classmethod
    def single_line(cls, name):
        if len(name.splitlines()) != 1 or '\t' in name:
            raise ValueError('نام باید تک‌خطی باشد.')
        return name

    @field_validator('gateways')
    @classmethod
    def valid_gateways(cls, values):
        if not set(values) <= GATEWAYS.keys() or len(set(values)) != len(values):
            raise ValueError('درگاه نامعتبر یا تکراری است.')
        return values


def present(campaign):
    return dict(id=campaign.id, name=campaign.name or 'پاداش کیف پول', starts_at=campaign.starts_at,
                ends_at=campaign.ends_at, minimum_toman=campaign.minimum_kopeks // 100,
                percent=campaign.percent, gateways=campaign.gateways)


@router.get('', dependencies=[Depends(require_permission('campaigns:read'))])
async def list_campaigns(db: AsyncSession = Depends(get_cabinet_db)):
    rows = await db.scalars(select(WalletBonusCampaign).where(WalletBonusCampaign.ends_at > datetime.now(UTC))
                            .order_by(WalletBonusCampaign.starts_at))
    return [present(row) for row in rows]


@router.post('', status_code=201, dependencies=[Depends(require_permission('campaigns:create'))])
async def create_campaign(request: CampaignInput, db: AsyncSession = Depends(get_cabinet_db)):
    values = request.model_dump()
    values['starts_at'] = request.starts_at or datetime.now(UTC)
    try:
        return present(await create_wallet_campaign(db, **values))
    except WalletCampaignConflict as error:
        raise HTTPException(409, str(error)) from error


@router.put('/{campaign_id}', dependencies=[Depends(require_permission('campaigns:edit'))])
async def edit_campaign(campaign_id: int, request: CampaignInput, db: AsyncSession = Depends(get_cabinet_db)):
    values = request.model_dump()
    values['starts_at'] = request.starts_at or datetime.now(UTC)
    try:
        return present(await create_wallet_campaign(db, campaign_id=campaign_id, **values))
    except WalletCampaignConflict as error:
        raise HTTPException(409, str(error)) from error


@router.delete('/{campaign_id}', status_code=204, dependencies=[Depends(require_permission('campaigns:delete'))])
async def delete_campaign(campaign_id: int, db: AsyncSession = Depends(get_cabinet_db)):
    try:
        await delete_wallet_campaign(db, campaign_id)
    except WalletCampaignConflict as error:
        raise HTTPException(409, str(error)) from error
