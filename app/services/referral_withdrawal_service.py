"""
Сервис для обработки запросов на вывод реферального баланса
с анализом на подозрительную активность (отмывание денег).
"""

import html
import json
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.localization.texts import get_texts
from app.utils.formatting import format_toman_number
from app.database.models import (
    ReferralEarning,
    Transaction,
    TransactionType,
    User,
    WithdrawalRequest,
    WithdrawalRequestStatus,
)


logger = structlog.get_logger(__name__)


_WITHDRAWAL_DETAIL_KEYS = {
    'LOW': 'ADMIN_WITHDRAWAL_DETAIL_LOW',
    'MEDIUM': 'ADMIN_WITHDRAWAL_DETAIL_MEDIUM',
    'HIGH': 'ADMIN_WITHDRAWAL_DETAIL_HIGH',
    'CRITICAL': 'ADMIN_WITHDRAWAL_DETAIL_CRITICAL',
    '🔴 РЕКОМЕНДУЕТСЯ ОТКЛОНИТЬ': 'ADMIN_WITHDRAWAL_DETAIL_REJECT',
    '🟠 ТРЕБУЕТ ПРОВЕРКИ': 'ADMIN_WITHDRAWAL_DETAIL_REVIEW_HIGH',
    '🟡 Рекомендуется проверить': 'ADMIN_WITHDRAWAL_DETAIL_REVIEW',
    '🟢 Можно одобрить': 'ADMIN_WITHDRAWAL_DETAIL_APPROVE',
    '🔴 Нет рефералов, но есть реферальный доход!': 'ADMIN_WITHDRAWAL_DETAIL_NO_REFERRALS',
    '⚠️ Весь доход от одного реферала': 'ADMIN_WITHDRAWAL_DETAIL_SINGLE_REFERRAL',
    'Заявка не найдена': 'ADMIN_WITHDRAWAL_DETAIL_NOT_FOUND',
    'Заявка уже обработана': 'ADMIN_WITHDRAWAL_DETAIL_PROCESSED',
    'Пользователь не найден': 'ADMIN_WITHDRAWAL_DETAIL_USER_NOT_FOUND',
    'Заявка не в статусе "одобрена"': 'ADMIN_WITHDRAWAL_DETAIL_NOT_APPROVED',
}
_WITHDRAWAL_DETAIL_PATTERNS = [
    (
        '🔴\\ Пополнил\\ (?P<v0>-?\\d+(?:\\.\\d+)?)(?:₽| تومان),\\ но\\ ничего\\ не\\ покупал!',
        'ADMIN_WITHDRAWAL_DETAIL_NO_PURCHASES',
        '🔴 Пополнил {v0}₽, но ничего не покупал!',
    ),
    (
        '🟠\\ Пополнил\\ (?P<v0>-?\\d+(?:\\.\\d+)?)(?:₽| تومان),\\ потратил\\ только\\ (?P<v1>-?\\d+(?:\\.\\d+)?)(?:₽| تومان)',
        'ADMIN_WITHDRAWAL_DETAIL_LOW_SPENDING',
        '🟠 Пополнил {v0}₽, потратил только {v1}₽',
    ),
    ('(?P<v0>-?\\d+(?:\\.\\d+)?)\\ пополнений/мес', 'ADMIN_WITHDRAWAL_DETAIL_TOPUP_COUNT', '{v0} пополнений/мес'),
    ('сумма\\ (?P<v0>-?\\d+(?:\\.\\d+)?)(?:₽| تومان)', 'ADMIN_WITHDRAWAL_DETAIL_TOPUP_AMOUNT', 'сумма {v0}₽'),
    (
        '⚠️\\ Подозрительная\\ активность\\ у\\ (?P<v0>-?\\d+(?:\\.\\d+)?)\\ реферала\\(ов\\)',
        'ADMIN_WITHDRAWAL_DETAIL_SUSPICIOUS',
        '⚠️ Подозрительная активность у {v0} реферала(ов)',
    ),
    (
        '⚠️\\ (?P<v0>-?\\d+(?:\\.\\d+)?)\\ начислений\\ за\\ неделю\\ \\((?P<v1>-?\\d+(?:\\.\\d+)?)(?:₽| تومان)\\)',
        'ADMIN_WITHDRAWAL_DETAIL_RECENT',
        '⚠️ {v0} начислений за неделю ({v1}₽)',
    ),
    (
        'Недостаточно\\ средств\\ на\\ балансе\\.\\ Баланс:\\ (?P<v0>-?\\d+(?:\\.\\d+)?)₽',
        'ADMIN_WITHDRAWAL_DETAIL_INSUFFICIENT',
        'Недостаточно средств на балансе. Баланс: {v0}₽',
    ),
]


def localize_withdrawal_detail(value: str, language: str = 'ru') -> str:
    """Translate only the service's closed vocabulary, preserving unknown details."""
    texts = get_texts(language)
    if key := _WITHDRAWAL_DETAIL_KEYS.get(value):
        return texts.t(key, value)
    for pattern, key, default in _WITHDRAWAL_DETAIL_PATTERNS:
        if match := re.fullmatch(pattern, value):
            values = match.groupdict()
            if language.split('-')[0].lower() == 'fa' and key == 'ADMIN_WITHDRAWAL_DETAIL_INSUFFICIENT':
                values['v0'] = format_toman_number(int(Decimal(values['v0']) * 100))
            return texts.t(key, default).format(**values)
    return value


def _to_int(value) -> int:
    """Приводит число из БД/JSON к int.

    PostgreSQL отдаёт ``SUM(bigint)`` как ``Decimal``, а старые записи
    ``risk_analysis`` сохранялись через ``json.dumps(default=str)`` и содержат
    суммы строками вроде ``"150000.00"``. Оба варианта должны безопасно
    превращаться в целые копейки.
    """
    if value is None or value == '':
        return 0
    try:
        return int(Decimal(str(value)))
    except (InvalidOperation, ValueError, TypeError, OverflowError):
        return 0


def _json_default(value):
    """JSON-сериализатор: Decimal — числом, остальное — строкой."""
    if isinstance(value, Decimal):
        return int(value)
    return str(value)



class ReferralWithdrawalService:
    """Сервис для обработки запросов на вывод реферального баланса."""

    # ==================== МЕТОДЫ РАСЧЁТА БАЛАНСОВ ====================

    async def get_total_referral_earnings(self, db: AsyncSession, user_id: int) -> int:
        """
        Получает ОБЩУЮ сумму реферальных начислений (за всё время).
        Возвращает сумму в копейках.
        """
        result = await db.execute(
            select(func.coalesce(func.sum(ReferralEarning.amount_kopeks), 0)).where(ReferralEarning.user_id == user_id)
        )
        return int(result.scalar() or 0)

    async def get_user_own_deposits(self, db: AsyncSession, user_id: int) -> int:
        """
        Получает сумму собственных пополнений пользователя (НЕ реферальные).
        Фильтрует по payment_method IS NOT NULL — реальные платежи всегда имеют payment_method.
        """
        result = await db.execute(
            select(func.coalesce(func.sum(Transaction.amount_kopeks), 0)).where(
                Transaction.user_id == user_id,
                Transaction.type == TransactionType.DEPOSIT.value,
                Transaction.is_completed == True,
                Transaction.payment_method.isnot(None),
            )
        )
        return int(result.scalar() or 0)

    async def get_first_referral_earning_date(self, db: AsyncSession, user_id: int) -> datetime | None:
        """
        Получает дату первого реферального начисления.
        """
        result = await db.execute(
            select(func.min(ReferralEarning.created_at)).where(ReferralEarning.user_id == user_id)
        )
        return result.scalar()

    async def get_user_spending(self, db: AsyncSession, user_id: int) -> int:
        """
        Получает сумму трат пользователя (покупки подписок, сброс трафика и т.д.).
        """
        result = await db.execute(
            select(func.coalesce(func.sum(Transaction.amount_kopeks), 0)).where(
                Transaction.user_id == user_id,
                Transaction.type.in_([TransactionType.SUBSCRIPTION_PAYMENT.value, TransactionType.WITHDRAWAL.value]),
                Transaction.is_completed == True,
            )
        )
        return abs(int(result.scalar() or 0))

    async def get_user_spending_after_first_earning(self, db: AsyncSession, user_id: int) -> int:
        """
        Получает сумму трат ПОСЛЕ первого реферального начисления.
        Только эти траты могут быть засчитаны как "потрачено из реф. баланса".
        """
        first_earning_date = await self.get_first_referral_earning_date(db, user_id)
        if not first_earning_date:
            return 0

        result = await db.execute(
            select(func.coalesce(func.sum(Transaction.amount_kopeks), 0)).where(
                Transaction.user_id == user_id,
                Transaction.type.in_([TransactionType.SUBSCRIPTION_PAYMENT.value, TransactionType.WITHDRAWAL.value]),
                Transaction.is_completed == True,
                Transaction.created_at >= first_earning_date,
            )
        )
        return abs(int(result.scalar() or 0))

    async def get_withdrawn_amount(self, db: AsyncSession, user_id: int) -> int:
        """
        Получает сумму уже выведенных средств (одобренные/выполненные заявки).
        """
        result = await db.execute(
            select(func.coalesce(func.sum(WithdrawalRequest.amount_kopeks), 0)).where(
                WithdrawalRequest.user_id == user_id,
                WithdrawalRequest.status.in_(
                    [WithdrawalRequestStatus.APPROVED.value, WithdrawalRequestStatus.COMPLETED.value]
                ),
            )
        )
        return int(result.scalar() or 0)

    async def get_pending_withdrawal_amount(self, db: AsyncSession, user_id: int) -> int:
        """
        Получает сумму заявок в ожидании (заморожено).
        """
        result = await db.execute(
            select(func.coalesce(func.sum(WithdrawalRequest.amount_kopeks), 0)).where(
                WithdrawalRequest.user_id == user_id, WithdrawalRequest.status == WithdrawalRequestStatus.PENDING.value
            )
        )
        return int(result.scalar() or 0)

    async def get_referral_balance_stats(self, db: AsyncSession, user_id: int) -> dict:
        """
        Получает полную статистику реферального баланса.

        Доступный реферальный баланс = min(баланс кошелька, заработано - выведено - в ожидании).
        Партнёр не может вывести больше, чем реально лежит в кошельке (User.balance_kopeks),
        и не больше, чем заработал минус уже выведенные/замороженные средства.
        """
        total_earned = await self.get_total_referral_earnings(db, user_id)
        own_deposits = await self.get_user_own_deposits(db, user_id)
        spending = await self.get_user_spending(db, user_id)
        spending_after_earning = await self.get_user_spending_after_first_earning(db, user_id)
        withdrawn = await self.get_withdrawn_amount(db, user_id)
        pending = await self.get_pending_withdrawal_amount(db, user_id)

        # Текущий баланс кошелька — реальный ограничитель вывода
        user = await db.get(User, user_id)
        user_balance = user.balance_kopeks if user else 0

        # referral_spent — для аналитики/отображения, больше НЕ влияет на available_referral
        referral_spent = min(spending_after_earning, total_earned)

        # Реферальное право: сколько заработано минус выведено/заморожено
        referral_entitlement = max(0, total_earned - withdrawn - pending)

        # Доступный реферальный баланс: мин(кошелёк, реферальное право)
        # Нельзя вывести больше, чем лежит в кошельке
        available_referral = min(user_balance, referral_entitlement)

        # Если разрешено выводить и свой баланс
        if not settings.REFERRAL_WITHDRAWAL_ONLY_REFERRAL_BALANCE:
            # Весь кошелёк доступен к выводу (уже ограничен user_balance)
            available_total = user_balance
        else:
            available_total = available_referral

        return {
            'total_earned': int(total_earned),  # Всего заработано с рефералов
            'own_deposits': int(own_deposits),  # Собственные пополнения
            'spending': int(spending),  # Потрачено на подписки и пр.
            'referral_spent': int(referral_spent),  # Сколько реф. баланса потрачено (аналитика)
            'withdrawn': int(withdrawn),  # Уже выведено
            'pending': int(pending),  # На рассмотрении
            'available_referral': int(available_referral),  # Доступно реф. баланса
            'available_total': int(available_total),  # Всего доступно к выводу
            'only_referral_mode': settings.REFERRAL_WITHDRAWAL_ONLY_REFERRAL_BALANCE,
        }

    async def get_available_for_withdrawal(self, db: AsyncSession, user_id: int) -> int:
        """Получает сумму, доступную для вывода."""
        stats = await self.get_referral_balance_stats(db, user_id)
        return stats['available_total']

    # ==================== ПРОВЕРКИ ====================

    async def get_last_withdrawal_request(self, db: AsyncSession, user_id: int) -> WithdrawalRequest | None:
        """Получает последнюю заявку на вывод пользователя."""
        result = await db.execute(
            select(WithdrawalRequest)
            .where(WithdrawalRequest.user_id == user_id)
            .order_by(WithdrawalRequest.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def can_request_withdrawal(
        self, db: AsyncSession, user_id: int, *, stats: dict | None = None, language: str = 'fa'
    ) -> tuple[bool, str, dict]:
        """
        Проверяет, может ли пользователь запросить вывод.
        Возвращает (can_request, reason, stats).
        Принимает предвычисленные stats для избежания повторного запроса.
        """
        texts = get_texts(language)

        if not settings.is_referral_withdrawal_enabled():
            return (
                False,
                texts.t('REFERRAL_WITHDRAWAL_DISABLED', 'Функция вывода реферального баланса отключена'),
                {
                    'total_earned': 0,
                    'own_deposits': 0,
                    'spending': 0,
                    'referral_spent': 0,
                    'withdrawn': 0,
                    'pending': 0,
                    'available_referral': 0,
                    'available_total': 0,
                    'only_referral_mode': settings.REFERRAL_WITHDRAWAL_ONLY_REFERRAL_BALANCE,
                },
            )

        # Проверяем доступный баланс
        if stats is None:
            stats = await self.get_referral_balance_stats(db, user_id)
        available = _to_int(stats.get('available_total'))
        min_amount = settings.REFERRAL_WITHDRAWAL_MIN_AMOUNT_KOPEKS

        if available < min_amount:
            return False, texts.t('REFERRAL_WITHDRAWAL_MIN_AMOUNT_CHECK', 'Минимальная сумма вывода: {min_amount} تومان. Доступно: {available} تومان').format(min_amount=format_toman_number(min_amount), available=format_toman_number(available)), stats

        # Проверяем cooldown (пропускаем в тестовом режиме)
        last_request = await self.get_last_withdrawal_request(db, user_id)
        if last_request:
            # В тестовом режиме пропускаем проверку cooldown
            if not settings.REFERRAL_WITHDRAWAL_TEST_MODE:
                cooldown_days = settings.REFERRAL_WITHDRAWAL_COOLDOWN_DAYS
                cooldown_end = last_request.created_at + timedelta(days=cooldown_days)

                if datetime.now(UTC) < cooldown_end:
                    days_left = (cooldown_end - datetime.now(UTC)).days + 1
                    return False, texts.t('REFERRAL_WITHDRAWAL_COOLDOWN_REMAINING', 'Следующий запрос на вывод будет доступен через {days} дн.').format(days=days_left), stats

            # Проверяем, нет ли активной заявки
            if last_request.status == WithdrawalRequestStatus.PENDING.value:
                return False, texts.t('REFERRAL_WITHDRAWAL_ALREADY_PENDING', 'У вас уже есть активная заявка на рассмотрении'), stats

        return True, 'OK', stats

    # ==================== АНАЛИЗ НА ОТМЫВАНИЕ ====================

    async def analyze_for_money_laundering(self, db: AsyncSession, user_id: int) -> dict:
        """
        Детальный анализ активности пользователя на предмет отмывания денег.
        """
        analysis = {'risk_score': 0, 'risk_level': 'low', 'recommendation': 'approve', 'flags': [], 'details': {}}

        texts = get_texts()

        # Получаем статистику баланса
        balance_stats = await self.get_referral_balance_stats(db, user_id)
        analysis['details']['balance_stats'] = balance_stats

        # 1. ПРОВЕРКА: Пользователь пополнил но не покупал подписки
        own_deposits = balance_stats['own_deposits']
        spending = balance_stats['spending']
        ratio_threshold = settings.REFERRAL_WITHDRAWAL_SUSPICIOUS_NO_PURCHASES_RATIO

        if own_deposits > 0 and spending == 0:
            analysis['risk_score'] += 40
            analysis['flags'].append(
                texts.t('REFERRAL_WITHDRAWAL_FLAG_NO_PURCHASE', '🔴 Пополнил {amount} تومان, но ничего не покупал!').format(
                    amount=str(Decimal(own_deposits) / 100)
                )
            )
        elif own_deposits > spending * ratio_threshold and spending > 0:
            analysis['risk_score'] += 25
            analysis['flags'].append(
                texts.t('REFERRAL_WITHDRAWAL_FLAG_LOW_SPENDING', '🟠 Пополнил {deposits} تومان, потратил только {spent} تومان').format(
                    deposits=str(Decimal(own_deposits) / 100), spent=str(Decimal(spending) / 100)
                )
            )

        # 2. Получаем информацию о рефералах
        referrals = await db.execute(select(User).where(User.referred_by_id == user_id))
        referrals_list = referrals.scalars().all()
        referral_count = len(referrals_list)
        analysis['details']['referral_count'] = referral_count

        if referral_count == 0 and balance_stats['total_earned'] > 0:
            analysis['risk_score'] += 50
            analysis['flags'].append(texts.t('REFERRAL_WITHDRAWAL_FLAG_NO_REFERRALS', '🔴 Нет рефералов, но есть реферальный доход!'))

        # 3. Анализ пополнений каждого реферала
        referral_ids = [r.id for r in referrals_list]
        suspicious_referrals = []

        if referral_ids:
            month_ago = datetime.now(UTC) - timedelta(days=30)

            # Одним запросом получаем статистику реальных пополнений всех рефералов за месяц
            # (исключаем промо-бонусы с payment_method=NULL)
            ref_deposits_result = await db.execute(
                select(
                    Transaction.user_id,
                    func.count().label('count'),
                    func.coalesce(func.sum(Transaction.amount_kopeks), 0).label('total'),
                )
                .where(
                    Transaction.user_id.in_(referral_ids),
                    Transaction.type == TransactionType.DEPOSIT.value,
                    Transaction.is_completed == True,
                    Transaction.created_at >= month_ago,
                    Transaction.payment_method.isnot(None),
                )
                .group_by(Transaction.user_id)
            )
            ref_deposit_map = {
                row.user_id: (_to_int(row.count), _to_int(row.total)) for row in ref_deposits_result.all()
            }

            referrals_by_id = {r.id: r for r in referrals_list}
            max_deposits = settings.REFERRAL_WITHDRAWAL_SUSPICIOUS_MAX_DEPOSITS_PER_MONTH
            min_suspicious = settings.REFERRAL_WITHDRAWAL_SUSPICIOUS_MIN_DEPOSIT_KOPEKS

            for ref_id, (deposit_count, deposit_total) in ref_deposit_map.items():
                ref_user = referrals_by_id.get(ref_id)
                ref_name = ref_user.full_name if ref_user else f'ID{ref_id}'

                suspicious_flags = []

                if deposit_count > max_deposits:
                    analysis['risk_score'] += 15
                    suspicious_flags.append(
                        texts.t('REFERRAL_WITHDRAWAL_FLAG_MANY_DEPOSITS', '{count} пополнений/мес').format(count=deposit_count)
                    )

                if deposit_total > min_suspicious:
                    analysis['risk_score'] += 10
                    suspicious_flags.append(
                        texts.t('REFERRAL_WITHDRAWAL_FLAG_LARGE_AMOUNT', 'сумма {amount} تومان').format(
                            amount=str(Decimal(deposit_total) / 100)
                        )
                    )

                if suspicious_flags:
                    suspicious_referrals.append(
                        {
                            'name': ref_name,
                            'deposits_count': deposit_count,
                            'deposits_total': deposit_total,
                            'flags': suspicious_flags,
                        }
                    )

            analysis['details']['suspicious_referrals'] = suspicious_referrals

            if suspicious_referrals:
                analysis['flags'].append(
                    texts.t('REFERRAL_WITHDRAWAL_FLAG_SUSPICIOUS_REFERRALS', '⚠️ Подозрительная активность у {count} реферала(ов)').format(
                        count=len(suspicious_referrals)
                    )
                )

            # Общая статистика по рефералам (за всё время, только реальные платежи)
            all_ref_deposits = await db.execute(
                select(
                    func.count(func.distinct(Transaction.user_id)).label('paying_count'),
                    func.count().label('total_deposits'),
                    func.coalesce(func.sum(Transaction.amount_kopeks), 0).label('total_amount'),
                ).where(
                    Transaction.user_id.in_(referral_ids),
                    Transaction.type == TransactionType.DEPOSIT.value,
                    Transaction.is_completed == True,
                    Transaction.payment_method.isnot(None),
                )
            )
            ref_stats = all_ref_deposits.fetchone()
            paying_referrals = _to_int(ref_stats.paying_count) if ref_stats else 0
            total_deposits = _to_int(ref_stats.total_deposits) if ref_stats else 0
            total_amount = _to_int(ref_stats.total_amount) if ref_stats else 0
            analysis['details']['referral_deposits'] = {
                'paying_referrals': paying_referrals,
                'total_deposits': total_deposits,
                'total_amount': total_amount,
            }

            # Проверка: только 1 платящий реферал
            if paying_referrals == 1 and balance_stats['total_earned'] > 50000:
                analysis['risk_score'] += 20
                analysis['flags'].append(texts.t('REFERRAL_WITHDRAWAL_FLAG_SINGLE_REFERRAL', '⚠️ Весь доход от одного реферала'))

        # 4. Анализ реферальных начислений по типам
        earnings = await db.execute(
            select(
                ReferralEarning.reason,
                func.count().label('count'),
                func.sum(ReferralEarning.amount_kopeks).label('total'),
            )
            .where(ReferralEarning.user_id == user_id)
            .group_by(ReferralEarning.reason)
        )
        earnings_by_reason = {
            r.reason: {'count': _to_int(r.count), 'total': _to_int(r.total)} for r in earnings.fetchall()
        }
        analysis['details']['earnings_by_reason'] = earnings_by_reason

        # 5. Проверка: много начислений за последнюю неделю
        week_ago = datetime.now(UTC) - timedelta(days=7)
        recent_earnings = await db.execute(
            select(func.count(), func.coalesce(func.sum(ReferralEarning.amount_kopeks), 0)).where(
                ReferralEarning.user_id == user_id, ReferralEarning.created_at >= week_ago
            )
        )
        recent_data = recent_earnings.fetchone()
        recent_count = _to_int(recent_data[0]) if recent_data else 0
        recent_amount = _to_int(recent_data[1]) if recent_data else 0

        if recent_count > 20:
            analysis['risk_score'] += 15
            analysis['flags'].append(
                texts.t('REFERRAL_WITHDRAWAL_FLAG_RECENT_EARNINGS', '⚠️ {count} начислений за неделю ({amount} تومان)').format(
                    count=recent_count, amount=str(Decimal(recent_amount) / 100)
                )
            )

        analysis['details']['recent_activity'] = {
            'week_earnings_count': recent_count,
            'week_earnings_amount': recent_amount,
        }

        # ==================== ИТОГОВАЯ ОЦЕНКА ====================

        score = analysis['risk_score']

        # Ограничиваем максимум
        score = min(score, 100)
        analysis['risk_score'] = score

        if score >= 70:
            analysis['risk_level'] = 'critical'
            analysis['recommendation'] = 'reject'
            analysis['recommendation_text'] = texts.t('REFERRAL_WITHDRAWAL_RECOMMENDATION_REJECT', '🔴 РЕКОМЕНДУЕТСЯ ОТКЛОНИТЬ')
        elif score >= 50:
            analysis['risk_level'] = 'high'
            analysis['recommendation'] = 'review'
            analysis['recommendation_text'] = texts.t('REFERRAL_WITHDRAWAL_RECOMMENDATION_REVIEW', '🟠 ТРЕБУЕТ ПРОВЕРКИ')
        elif score >= 30:
            analysis['risk_level'] = 'medium'
            analysis['recommendation'] = 'review'
            analysis['recommendation_text'] = texts.t('REFERRAL_WITHDRAWAL_RECOMMENDATION_CHECK', '🟡 Рекомендуется проверить')
        else:
            analysis['risk_level'] = 'low'
            analysis['recommendation'] = 'approve'
            analysis['recommendation_text'] = texts.t('REFERRAL_WITHDRAWAL_RECOMMENDATION_APPROVE', '🟢 Можно одобрить')

        return analysis

    # ==================== СОЗДАНИЕ И УПРАВЛЕНИЕ ЗАЯВКАМИ ====================

    async def create_withdrawal_request(
        self, db: AsyncSession, user_id: int, amount_kopeks: int, payment_details: str, *, language: str = 'fa'
    ) -> tuple[WithdrawalRequest | None, str]:
        """
        Создаёт заявку на вывод с анализом на отмывание.
        Возвращает (request, error_message).
        """
        texts = get_texts(language)
        # Блокируем строку пользователя для предотвращения параллельного создания заявок
        await db.execute(select(User).where(User.id == user_id).with_for_update())

        # Проверяем возможность вывода (stats возвращаются для переиспользования)
        can_request, reason, stats = await self.can_request_withdrawal(db, user_id, language=language)
        if not can_request:
            return None, reason

        amount_kopeks = _to_int(amount_kopeks)
        if amount_kopeks <= 0:
            return None, texts.t('REFERRAL_WITHDRAWAL_INVALID_AMOUNT', '❌ Введите положительную сумму')
        available = _to_int(stats.get('available_total'))

        if amount_kopeks > available:
            return None, texts.t('REFERRAL_WITHDRAWAL_NOT_ENOUGH', 'Недостаточно средств. Доступно: {amount} تومان').format(amount=format_toman_number(available))

        # В режиме "только реф. баланс" проверяем реф. баланс
        if settings.REFERRAL_WITHDRAWAL_ONLY_REFERRAL_BALANCE:
            available_referral = _to_int(stats.get('available_referral'))
            if amount_kopeks > available_referral:
                return None, texts.t('REFERRAL_WITHDRAWAL_NOT_ENOUGH_REF', 'Недостаточно реферального баланса. Доступно: {amount} تومان').format(amount=format_toman_number(available_referral))

        # Анализируем на отмывание
        analysis = await self.analyze_for_money_laundering(db, user_id)

        # Создаём заявку
        request = WithdrawalRequest(
            user_id=user_id,
            amount_kopeks=amount_kopeks,
            payment_details=payment_details,
            risk_score=analysis['risk_score'],
            risk_analysis=json.dumps(analysis, ensure_ascii=False, default=_json_default),
        )

        db.add(request)
        await db.commit()
        await db.refresh(request)

        return request, ''

    async def get_pending_requests(self, db: AsyncSession) -> list[WithdrawalRequest]:
        """Получает все ожидающие заявки на вывод."""
        result = await db.execute(
            select(WithdrawalRequest)
            .where(WithdrawalRequest.status == WithdrawalRequestStatus.PENDING.value)
            .order_by(WithdrawalRequest.created_at.asc())
        )
        return result.scalars().all()

    async def get_all_requests(self, db: AsyncSession, limit: int = 50, offset: int = 0) -> list[WithdrawalRequest]:
        """Получает все заявки на вывод (журнал)."""
        result = await db.execute(
            select(WithdrawalRequest).order_by(WithdrawalRequest.created_at.desc()).limit(limit).offset(offset)
        )
        return result.scalars().all()

    async def approve_request(
        self, db: AsyncSession, request_id: int, admin_id: int, comment: str | None = None
    ) -> tuple[bool, str]:
        """
        Одобряет заявку на вывод и списывает средства с баланса.
        Возвращает (success, error_message).
        """
        result = await db.execute(select(WithdrawalRequest).where(WithdrawalRequest.id == request_id).with_for_update())
        request = result.scalar_one_or_none()

        if not request:
            return False, 'Заявка не найдена'

        if request.status != WithdrawalRequestStatus.PENDING.value:
            return False, 'Заявка уже обработана'

        # Получаем пользователя для списания с баланса (с блокировкой строки)
        user_result = await db.execute(select(User).where(User.id == request.user_id).with_for_update())
        user = user_result.scalar_one_or_none()

        if not user:
            return False, 'Пользователь не найден'

        # Списываем с баланса
        if user.balance_kopeks < request.amount_kopeks:
            return False, f'Недостаточно средств на балансе. Баланс: {Decimal(user.balance_kopeks) / 100:f}₽'

        user.balance_kopeks -= request.amount_kopeks

        # Создаём транзакцию списания
        withdrawal_tx = Transaction(
            user_id=request.user_id,
            type=TransactionType.WITHDRAWAL.value,
            amount_kopeks=-request.amount_kopeks,
            description=f'Вывод реферального баланса (заявка #{request.id})',
            is_completed=True,
            completed_at=datetime.now(UTC),
        )
        db.add(withdrawal_tx)

        # Обновляем статус заявки
        request.status = WithdrawalRequestStatus.APPROVED.value
        request.processed_by = admin_id
        request.processed_at = datetime.now(UTC)
        request.admin_comment = comment

        await db.commit()
        return True, ''

    async def reject_request(
        self, db: AsyncSession, request_id: int, admin_id: int, comment: str | None = None
    ) -> tuple[bool, str]:
        """Отклоняет заявку на вывод."""
        result = await db.execute(select(WithdrawalRequest).where(WithdrawalRequest.id == request_id).with_for_update())
        request = result.scalar_one_or_none()

        if not request:
            return False, 'Заявка не найдена'

        if request.status != WithdrawalRequestStatus.PENDING.value:
            return False, 'Заявка уже обработана'

        request.status = WithdrawalRequestStatus.REJECTED.value
        request.processed_by = admin_id
        request.processed_at = datetime.now(UTC)
        request.admin_comment = comment

        await db.commit()
        return True, ''

    async def complete_request(
        self, db: AsyncSession, request_id: int, admin_id: int, comment: str | None = None
    ) -> tuple[bool, str]:
        """Отмечает заявку как выполненную (деньги переведены)."""
        result = await db.execute(select(WithdrawalRequest).where(WithdrawalRequest.id == request_id).with_for_update())
        request = result.scalar_one_or_none()

        if not request:
            return False, 'Заявка не найдена'

        if request.status != WithdrawalRequestStatus.APPROVED.value:
            return False, 'Заявка не в статусе "одобрена"'

        request.status = WithdrawalRequestStatus.COMPLETED.value
        request.processed_by = admin_id
        request.processed_at = datetime.now(UTC)
        if comment:
            request.admin_comment = (request.admin_comment or '') + f'\n{comment}'

        await db.commit()
        return True, ''

    # ==================== ФОРМАТИРОВАНИЕ ====================

    def format_balance_stats_for_user(self, stats: dict, texts) -> str:
        """Форматирует статистику баланса для пользователя."""
        text = ''
        text += (
            texts.t('REFERRAL_WITHDRAWAL_STATS_EARNED', '📈 Всего заработано с рефералов: <b>{amount}</b>').format(
                amount=texts.format_price(stats['total_earned'])
            )
            + '\n'
        )

        text += (
            texts.t('REFERRAL_WITHDRAWAL_STATS_SPENT', '💳 Потрачено на подписки: <b>{amount}</b>').format(
                amount=texts.format_price(stats['referral_spent'])
            )
            + '\n'
        )

        text += (
            texts.t('REFERRAL_WITHDRAWAL_STATS_WITHDRAWN', '💸 Выведено: <b>{amount}</b>').format(
                amount=texts.format_price(stats['withdrawn'])
            )
            + '\n'
        )

        if stats['pending'] > 0:
            text += (
                texts.t('REFERRAL_WITHDRAWAL_STATS_PENDING', '⏳ На рассмотрении: <b>{amount}</b>').format(
                    amount=texts.format_price(stats['pending'])
                )
                + '\n'
            )

        text += '\n'
        text += (
            texts.t('REFERRAL_WITHDRAWAL_STATS_AVAILABLE', '✅ <b>Доступно к выводу: {amount}</b>').format(
                amount=texts.format_price(stats['available_total'])
            )
            + '\n'
        )

        if stats['only_referral_mode']:
            text += (
                texts.t('REFERRAL_WITHDRAWAL_ONLY_REF_MODE', '<i>ℹ️ Выводить можно только реферальный баланс</i>') + '\n'
            )

        return text

    def format_analysis_for_admin(self, analysis: dict, language: str = 'ru') -> str:
        """Форматирует анализ для отображения админу."""
        if not isinstance(analysis, dict):
            analysis = {}

        risk_emoji = {'low': '🟢', 'medium': '🟡', 'high': '🟠', 'critical': '🔴'}
        is_persian = (language or 'fa').split('-')[0].lower() == 'fa'

        def display_amount(value):
            minor_units = _to_int(value)
            return format_toman_number(minor_units) if is_persian else minor_units / 100

        text = (
            get_texts(language)
            .t(
                'ADMIN_WITHDRAWAL_UI_000',
                '\n🔍 <b>Анализ на подозрительную активность</b>\n\n{v0} Уровень риска: <b>{v1}</b>\n📊 Оценка риска: <b>{v2}/100</b>\n{v3}\n',
            )
            .format(
                v0=risk_emoji.get(str(analysis.get('risk_level') or 'low'), '⚪'),
                v1=localize_withdrawal_detail(str(analysis.get('risk_level') or 'low').upper(), language),
                v2=_to_int(analysis.get('risk_score')),
                v3=localize_withdrawal_detail(analysis.get('recommendation_text', ''), language),
            )
        )

        if analysis.get('flags'):
            text += get_texts(language).t('ADMIN_WITHDRAWAL_UI_001', '\n⚠️ <b>Предупреждения:</b>\n')
            for flag in analysis['flags']:
                text += f'  {localize_withdrawal_detail(flag, language)}\n'

        details = analysis.get('details') or {}
        if not isinstance(details, dict):
            details = {}

        # Статистика баланса
        if 'balance_stats' in details:
            bs = details.get('balance_stats') or {}
            if not isinstance(bs, dict):
                bs = {}
            text += get_texts(language).t('ADMIN_WITHDRAWAL_UI_002', '\n💰 <b>Баланс:</b>\n')
            text += (
                get_texts(language)
                .t('ADMIN_WITHDRAWAL_UI_003', '• Заработано с рефералов: {v0:.0f}₽\n')
                .format(v0=display_amount(bs.get('total_earned')))
            )
            text += (
                get_texts(language)
                .t('ADMIN_WITHDRAWAL_UI_004', '• Собственные пополнения: {v0:.0f}₽\n')
                .format(v0=display_amount(bs.get('own_deposits')))
            )
            text += (
                get_texts(language)
                .t('ADMIN_WITHDRAWAL_UI_005', '• Потрачено: {v0:.0f}₽\n')
                .format(v0=display_amount(bs.get('spending')))
            )
            text += (
                get_texts(language)
                .t('ADMIN_WITHDRAWAL_UI_006', '• Уже выведено: {v0:.0f}₽\n')
                .format(v0=display_amount(bs.get('withdrawn')))
            )

        # Статистика по рефералам
        if 'referral_deposits' in details:
            rd = details.get('referral_deposits') or {}
            if not isinstance(rd, dict):
                rd = {}
            text += get_texts(language).t('ADMIN_WITHDRAWAL_UI_007', '\n👥 <b>Рефералы:</b>\n')
            text += (
                get_texts(language)
                .t('ADMIN_WITHDRAWAL_UI_008', '• Всего: {v0}\n')
                .format(v0=details.get('referral_count', 0))
            )
            text += (
                get_texts(language).t('ADMIN_WITHDRAWAL_UI_009', '• Платящих: {v0}\n').format(v0=rd['paying_referrals'])
            )
            text += (
                get_texts(language)
                .t('ADMIN_WITHDRAWAL_UI_010', '• Всего пополнений: {v0} ({v1:.0f}₽)\n')
                .format(v0=rd['total_deposits'], v1=display_amount(rd.get('total_amount')))
            )

        # Подозрительные рефералы
        if details.get('suspicious_referrals'):
            text += get_texts(language).t('ADMIN_WITHDRAWAL_UI_011', '\n🚨 <b>Подозрительные рефералы:</b>\n')
            for sr in details['suspicious_referrals'][:5]:
                text += (
                    get_texts(language)
                    .t('ADMIN_WITHDRAWAL_UI_013', '• {v0}: {v1} поп., {v2:.0f}₽\n')
                    .format(v0=html.escape(sr['name']), v1=sr['deposits_count'], v2=display_amount(sr.get('deposits_total')))
                )
                text += (
                    get_texts(language)
                    .t('ADMIN_WITHDRAWAL_UI_014', '  Флаги: {v0}\n')
                    .format(v0=', '.join(localize_withdrawal_detail(flag, language) for flag in sr['flags']))
                )

        # Источники дохода
        if 'earnings_by_reason' in details:
            text += get_texts(language).t('ADMIN_WITHDRAWAL_UI_012', '\n📊 <b>Источники дохода:</b>\n')
            reason_names = {
                'referral_first_topup': get_texts(language).t('ADMIN_WITHDRAWAL_UI_015', 'Бонус за 1-е пополнение'),
                'referral_commission_topup': get_texts(language).t('ADMIN_WITHDRAWAL_UI_016', 'Комиссия с пополнений'),
                'referral_commission': get_texts(language).t('ADMIN_WITHDRAWAL_UI_017', 'Комиссия с покупок'),
                'referral_registration_reward': get_texts(language).t('REFERRAL_EARNING_REASON_REGISTRATION', 'Registration reward'),
                'referral_days_reward': get_texts(language).t('REFERRAL_EARNING_REASON_DAYS', 'Subscription days'),
                'referral_days_bonus': get_texts(language).t('REFERRAL_EARNING_REASON_DAYS_BONUS', 'Bonus days'),
            }
            for reason, data in details['earnings_by_reason'].items():
                name = reason_names.get(reason)
                if name is None:
                    name = get_texts('fa').t('REFERRAL_EARNING_REASON_OTHER') if is_persian else reason
                text += (
                    get_texts(language)
                    .t('ADMIN_WITHDRAWAL_UI_018', '• {v0}: {v1} шт. ({v2:.0f}₽)\n')
                    .format(v0=name, v1=data['count'], v2=display_amount(data.get('total')))
                )

        return text


# Синглтон сервиса
referral_withdrawal_service = ReferralWithdrawalService()
