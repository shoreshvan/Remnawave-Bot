"""Handler for NOWPayments balance top-up (api.nowpayments.io, crypto intake)."""

import html

import structlog
from aiogram import types
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database.models import User
from app.keyboards.inline import get_back_keyboard
from app.keyboards.topup_amounts import get_topup_amount_keyboard
from app.localization.texts import get_texts
from app.services.payment_service import PaymentService
from app.states import BalanceStates
from app.utils.decorators import error_handler
from app.utils.formatting import format_toman_number


logger = structlog.get_logger(__name__)

NOWPAYMENTS_PAYMENT_METHODS = {'nowpayments'}

# Telegram caps callback_data at 64 bytes.
_NOWPAYMENTS_CHECK_PREFIX = 'nowpay_check|'


def _check_topup_restriction(db_user: User, texts) -> InlineKeyboardMarkup | None:
    """Checks the top-up restriction."""
    if not getattr(db_user, 'restriction_topup', False):
        return None

    keyboard = []
    support_url = settings.get_support_contact_url()
    if support_url:
        keyboard.append(
            [
                InlineKeyboardButton(
                    text=texts.t('USER_RESTRICTION_APPEAL_BUTTON', '\U0001f198 Обжаловать'),
                    url=support_url,
                )
            ]
        )
    keyboard.append([InlineKeyboardButton(text=texts.BACK, callback_data='menu_balance')])
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


async def _create_nowpayments_payment_and_respond(
    message_or_callback,
    db_user: User,
    db: AsyncSession,
    amount_kopeks: int,
    edit_message: bool = False,
):
    """Creates a NOWPayments invoice and sends the buyer the hosted pay page link."""
    texts = get_texts(db_user.language or 'fa')

    payment_service = PaymentService()
    # The hosted page displays this description to the buyer.
    description = settings.PAYMENT_BALANCE_TEMPLATE.format(
        service_name=settings.get_payment_service_name(texts.language),
        description=texts.t('PAYMENT_DESCRIPTION_BALANCE_TOPUP', 'Balance top-up'),
    )

    result = await payment_service.create_nowpayments_payment(
        db=db,
        user_id=db_user.id,
        amount_kopeks=amount_kopeks,
        description=description,
        language=db_user.language or 'fa',
    )

    if not result or not result.get('payment_url'):
        error_text = texts.t('PAYMENT_CREATE_ERROR', 'Не удалось создать платёж. Попробуйте позже.')
        if edit_message:
            await message_or_callback.edit_text(
                error_text, reply_markup=get_back_keyboard(db_user.language or 'fa'), parse_mode='HTML'
            )
        else:
            await message_or_callback.answer(error_text, parse_mode='HTML')
        return

    payment_url = result['payment_url']
    display_name = settings.get_nowpayments_display_name()
    amount_toman = format_toman_number(amount_kopeks)

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=texts.t('NOWPAYMENTS_PAY_BUTTON', '💳 پرداخت'), url=payment_url)],
            [
                InlineKeyboardButton(
                    text=texts.t('NOWPAYMENTS_CHECK_BUTTON', '✅ پرداخت کردم'),
                    callback_data=f'{_NOWPAYMENTS_CHECK_PREFIX}{result["order_id"]}',
                )
            ],
            [InlineKeyboardButton(text=texts.t('BACK_BUTTON', '◀️ Назад'), callback_data='menu_balance')],
        ]
    )

    response_text = texts.t(
        'NOWPAYMENTS_PAYMENT_CREATED',
        '💳 <b>پرداخت از طریق {name}</b>\n\n'
        'مبلغ: <b>{amount} تومان</b>\n\n'
        'از دکمه زیر وارد صفحه پرداخت شوید و ارز مورد نظرتان را انتخاب کنید.\n'
        'موجودی پس از تأیید شبکه به‌صورت خودکار شارژ می‌شود.',
    ).format(name=display_name, amount=amount_toman)

    if edit_message:
        await message_or_callback.edit_text(response_text, reply_markup=keyboard, parse_mode='HTML')
    else:
        await message_or_callback.answer(response_text, reply_markup=keyboard, parse_mode='HTML')

    logger.info('NOWPayments payment created', telegram_id=db_user.telegram_id, amount_kopeks=amount_kopeks)


@error_handler
async def process_nowpayments_payment_amount(
    message: types.Message,
    db_user: User,
    db: AsyncSession,
    amount_kopeks: int,
    state: FSMContext,
):
    """Handles the amount entered by the user for NOWPayments."""
    texts = get_texts(db_user.language or 'fa')

    restriction_kb = _check_topup_restriction(db_user, texts)
    if restriction_kb:
        reason = html.escape(
            getattr(db_user, 'restriction_reason', None)
            or texts.t('SEVERPAY_RESTRICTION_DEFAULT_REASON', 'Действие ограничено администратором')
        )
        await message.answer(
            texts.t(
                'SEVERPAY_TOPUP_RESTRICTED', '\U0001f6ab <b>Пополнение ограничено</b>\n\n{reason}'
            ).format(reason=reason),
            parse_mode='HTML',
            reply_markup=restriction_kb,
        )
        await state.clear()
        return

    min_amount = settings.NOWPAYMENTS_MIN_AMOUNT_KOPEKS
    max_amount = settings.NOWPAYMENTS_MAX_AMOUNT_KOPEKS

    if amount_kopeks < min_amount:
        await message.answer(
            texts.t('PAYMENT_AMOUNT_TOO_LOW', 'Минимальная сумма пополнения: {min_amount} تومان').format(
                min_amount=format_toman_number(min_amount)
            ),
            reply_markup=get_back_keyboard(db_user.language or 'fa'),
            parse_mode='HTML',
        )
        return

    if amount_kopeks > max_amount:
        await message.answer(
            texts.t('PAYMENT_AMOUNT_TOO_HIGH', 'Максимальная сумма пополнения: {max_amount} تومان').format(
                max_amount=format_toman_number(max_amount)
            ),
            reply_markup=get_back_keyboard(db_user.language or 'fa'),
            parse_mode='HTML',
        )
        return

    if amount_kopeks % 100 != 0:
        await message.answer(
            texts.t('NOWPAYMENTS_AMOUNT_MUST_BE_WHOLE', 'مبلغ باید به تومان کامل باشد (بدون خرده).'),
            reply_markup=get_back_keyboard(db_user.language or 'fa'),
            parse_mode='HTML',
        )
        return

    await state.clear()

    await _create_nowpayments_payment_and_respond(
        message_or_callback=message,
        db_user=db_user,
        db=db,
        amount_kopeks=amount_kopeks,
        edit_message=False,
    )


@error_handler
async def start_nowpayments_topup(
    callback: types.CallbackQuery,
    db_user: User,
    db: AsyncSession,
    state: FSMContext,
):
    """Starts the amount-entry FSM for NOWPayments."""
    texts = get_texts(db_user.language or 'fa')

    restriction_kb = _check_topup_restriction(db_user, texts)
    if restriction_kb:
        reason = html.escape(
            getattr(db_user, 'restriction_reason', None)
            or texts.t('SEVERPAY_RESTRICTION_DEFAULT_REASON', 'Действие ограничено администратором')
        )
        await callback.message.edit_text(
            texts.t(
                'SEVERPAY_TOPUP_RESTRICTED', '\U0001f6ab <b>Пополнение ограничено</b>\n\n{reason}'
            ).format(reason=reason),
            parse_mode='HTML',
            reply_markup=restriction_kb,
        )
        return

    await state.set_state(BalanceStates.waiting_for_amount)
    await state.update_data(payment_method='nowpayments')

    min_amount = settings.NOWPAYMENTS_MIN_AMOUNT_KOPEKS
    max_amount = settings.NOWPAYMENTS_MAX_AMOUNT_KOPEKS

    display_name = settings.get_nowpayments_display_name()
    keyboard = await get_topup_amount_keyboard('nowpayments', db_user.language or 'fa')

    await callback.message.edit_text(
        texts.t(
            'NOWPAYMENTS_ENTER_AMOUNT',
            '💳 <b>پرداخت از طریق {name}</b>\n\n'
            'مبلغ شارژ را به تومان وارد کنید. معادل دلاری آن محاسبه و در صفحه پرداخت نمایش داده می‌شود.\n\n'
            'حداقل: {min_amount} تومان\n'
            'حداکثر: {max_amount} تومان',
        ).format(
            name=display_name,
            min_amount=format_toman_number(min_amount),
            max_amount=format_toman_number(max_amount),
        ),
        parse_mode='HTML',
        reply_markup=keyboard,
    )


@error_handler
async def handle_nowpayments_check(
    callback: types.CallbackQuery,
    db_user: User,
    db: AsyncSession,
    state: FSMContext,
):
    """«پرداخت کردم» — immediate status check via the NOWPayments API."""
    texts = get_texts(db_user.language or 'fa')
    order_id = (callback.data or '').removeprefix(_NOWPAYMENTS_CHECK_PREFIX)

    service = PaymentService(callback.bot)
    result = await service.check_nowpayments_payment_status(db, order_id)

    if not result:
        await callback.answer(
            texts.t('NOWPAYMENTS_CHECK_ERROR', 'خطا در استعلام وضعیت. دوباره تلاش کنید.'), show_alert=True
        )
        return

    if result.get('is_paid'):
        await state.clear()
        await callback.answer(
            texts.t('NOWPAYMENTS_CHECK_PAID', '✅ پرداخت تأیید و موجودی شارژ شد.'), show_alert=True
        )
        return

    status = (result.get('status') or '').lower()
    if status == 'amount_mismatch':
        await callback.answer(
            texts.t(
                'PAYMENT_CHECK_AMOUNT_MISMATCH',
                '⚠️ مبلغ گزارش‌شده با فاکتور مطابقت ندارد. پرداخت خودکار تأیید نشد؛ برای بررسی با پشتیبانی تماس بگیرید.',
            ),
            show_alert=True,
        )
        return
    if status == 'expired':
        await state.clear()
        await callback.answer(
            texts.t(
                'NOWPAYMENTS_CHECK_EXPIRED',
                '⌛ مهلت پرداخت تمام شد. لطفاً یک پرداخت جدید ایجاد کنید.',
            ),
            show_alert=True,
        )
        return

    if status in ('failed', 'refunded', 'cancelled'):
        await state.clear()
        await callback.answer(
            texts.t(
                'NOWPAYMENTS_CHECK_FAILED',
                '❌ پرداخت ناموفق بود. در صورت نیاز یک پرداخت جدید ایجاد کنید.',
            ),
            show_alert=True,
        )
        return

    if status == 'manual_review':
        await state.clear()
        await callback.answer(
            texts.t(
                'NOWPAYMENTS_CHECK_MANUAL',
                '⚠️ مبلغ واریزی کمتر از مبلغ فاکتور است و در انتظار بررسی پشتیبانی است.',
            ),
            show_alert=True,
        )
        return

    await callback.answer(
        texts.t(
            'NOWPAYMENTS_CHECK_PENDING',
            '⏳ پرداخت هنوز در شبکه تأیید نشده. کمی بعد دوباره بزنید.',
        ),
        show_alert=True,
    )
