from sqlalchemy import select

from app.database.crud.transaction import create_transaction
from app.database.models import PaymentMethod, TransactionType, WalletBonusCampaign


GATEWAYS = {
    PaymentMethod.NOWPAYMENTS.value: 'NOWPayments',
    PaymentMethod.ATLASPAY.value: 'اطلس‌پی',
    PaymentMethod.TONPAYS.value: 'تون‌پی',
    PaymentMethod.HOOSHPAY.value: 'هوش‌پی',
}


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
            description=f'پاداش شارژ {campaign.percent}٪ · کمپین {campaign.id} · پرداخت {deposit.id}',
            payment_method=PaymentMethod.BALANCE, external_id=f'wallet-bonus:{deposit.id}', commit=False,
        )
        user.balance_kopeks += bonus
    return bonus
