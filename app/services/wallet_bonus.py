from datetime import UTC, datetime

from sqlalchemy import select, text

from app.database.crud.transaction import create_transaction
from app.database.models import PaymentMethod, TransactionType, WalletBonusCampaign


GATEWAYS = {
    PaymentMethod.NOWPAYMENTS.value: 'NOWPayments',
    PaymentMethod.ATLASPAY.value: 'اطلس‌پی',
    PaymentMethod.TONPAYS.value: 'تون‌پی',
    PaymentMethod.HOOSHPAY.value: 'هوش‌پی',
}


class WalletCampaignConflict(ValueError):
    pass


async def _lock_campaign_schedule(db):
    # Serialize competing admin submissions on the production database.
    if db.get_bind().dialect.name == 'postgresql':
        await db.execute(text('SELECT pg_advisory_xact_lock(145, 1)'))
    elif db.get_bind().dialect.name == 'sqlite':
        await db.execute(text('UPDATE wallet_bonus_campaigns SET percent = percent WHERE 0'))


async def _current_campaign(db, campaign_id, now):
    campaign = await db.get(WalletBonusCampaign, campaign_id, populate_existing=True)
    if campaign is None or campaign.ends_at <= now:
        raise WalletCampaignConflict('کمپین پایان یافته یا حذف شده است.')
    return campaign


async def delete_wallet_campaign(db, campaign_id):
    await _lock_campaign_schedule(db)
    now = datetime.now(UTC)
    campaign = await _current_campaign(db, campaign_id, now)
    if campaign.starts_at < now:
        campaign.ends_at = now
    else:
        await db.delete(campaign)
    await db.commit()


async def create_wallet_campaign(db, *, name, starts_at, ends_at, minimum_toman, percent, gateways, campaign_id=None):
    await _lock_campaign_schedule(db)
    now = datetime.now(UTC)
    previous = await _current_campaign(db, campaign_id, now) if campaign_id is not None else None
    starts = max(now, starts_at)
    ends = ends_at
    query = select(WalletBonusCampaign.id).where(
        WalletBonusCampaign.starts_at < ends, WalletBonusCampaign.ends_at > starts,
    )
    if previous is not None:
        query = query.where(WalletBonusCampaign.id != previous.id)
    overlap = await db.scalar(query.limit(1))
    if ends <= starts or overlap is not None:
        await db.rollback()
        raise WalletCampaignConflict('بازه پایان یافته یا با کمپین دیگری تداخل دارد.')
    if previous is not None and previous.starts_at < now:
        # Preserve the old terms for payments confirmed before this edit.
        previous.ends_at = now
        previous = None
    campaign = previous if previous is not None else WalletBonusCampaign()
    campaign.name = name
    campaign.starts_at = starts
    campaign.ends_at = ends
    campaign.minimum_kopeks = minimum_toman * 100
    campaign.percent = percent
    campaign.gateways = gateways
    db.add(campaign)
    await db.commit()
    await db.refresh(campaign)
    return campaign


async def active_wallet_campaign(db, moment):
    return await db.scalar(
        select(WalletBonusCampaign)
        .where(
            WalletBonusCampaign.starts_at <= moment,
            WalletBonusCampaign.ends_at > moment,
        )
        .limit(1)
    )


async def apply_wallet_bonus(db, *, user, deposit, method, paid_at, amount_kopeks):
    """Caller holds payment and wallet locks and commits both credits together."""
    campaign = await active_wallet_campaign(db, paid_at)
    if not campaign or method.value not in campaign.gateways or amount_kopeks <= campaign.minimum_kopeks:
        return 0
    # Wallet uses hundredths of a toman. Award only whole tomans.
    bonus = (amount_kopeks * campaign.percent // 10_000) * 100
    if bonus:
        await create_transaction(
            db, user_id=user.id, type=TransactionType.TOPUP_BONUS, amount_kopeks=bonus,
            description=f'پاداش شارژ {campaign.percent}٪ · {campaign.name or "پاداش کیف پول"} · پرداخت {deposit.id}',
            payment_method=PaymentMethod.BALANCE, external_id=f'wallet-bonus:{deposit.id}', commit=False,
        )
        user.balance_kopeks += bonus
    return bonus
