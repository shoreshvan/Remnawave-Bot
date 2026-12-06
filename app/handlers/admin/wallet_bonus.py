from datetime import UTC, datetime
from unicodedata import decimal

from aiogram import Dispatcher, F, types
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from sqlalchemy import select, text

from app.database.models import WalletBonusCampaign
from app.services.wallet_bonus import GATEWAYS
from app.utils.decorators import admin_required
from app.utils.timezone import get_local_timezone


class WalletBonusSetup(StatesGroup):
    terms = State()
    gateways = State()


def button(label, action):
    return types.InlineKeyboardButton(text=label, callback_data=action)


def keyboard(rows):
    return types.InlineKeyboardMarkup(inline_keyboard=rows)


def local_time(value):
    return value.astimezone(get_local_timezone()).strftime('%Y-%m-%d %H:%M')


def parse_time(value):
    naive = datetime.strptime(value, '%Y-%m-%d %H:%M')
    zone = get_local_timezone()
    local = naive.replace(tzinfo=zone)
    if local.utcoffset() != local.replace(fold=1).utcoffset():
        raise ValueError
    return local.astimezone(UTC)


@admin_required
async def menu(callback: types.CallbackQuery, db, state: FSMContext):
    await state.clear()
    campaigns = await db.scalars(
        select(WalletBonusCampaign).where(WalletBonusCampaign.ends_at > datetime.now(UTC))
        .order_by(WalletBonusCampaign.starts_at).limit(10)
    )
    lines = [f'پاداش شارژ کیف پول · ساعت {get_local_timezone()}']
    for campaign in campaigns:
        names = '، '.join(GATEWAYS[g] for g in campaign.gateways)
        lines.append(
            f'{local_time(campaign.starts_at)} تا {local_time(campaign.ends_at)}\n'
            f'{campaign.percent}٪ برای شارژ بیشتر از {campaign.minimum_kopeks // 100:,} تومان · {names}'
        )
    if len(lines) == 1:
        lines.append('کمپین فعال یا زمان‌بندی‌شده‌ای وجود ندارد.')
    await callback.message.edit_text('\n\n'.join(lines), reply_markup=keyboard([
        [button('تعریف کمپین', 'wallet_bonus_new')], [button('بازگشت', 'admin_campaigns')],
    ]))
    await callback.answer()


@admin_required
async def start(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(WalletBonusSetup.terms)
    await callback.message.edit_text(
        f'زمان‌ها به وقت {get_local_timezone()} و تاریخ‌ها میلادی هستند. چهار خط بفرستید:\n'
        '۱. شروع (همین حالا یا تاریخ و ساعت)\n۲. پایان (تاریخ و ساعت)\n'
        '۳. مبلغی که هر شارژ باید از آن بیشتر باشد، به تومان\n۴. درصد پاداش (۱ تا ۱۰۰)\n\n'
        'نمونه:\n<code>همین حالا\n2027-01-15 22:00\n100000\n20</code>',
        reply_markup=keyboard([[button('انصراف', 'wallet_bonus_menu')]]),
    )
    await callback.answer()


def gateway_keyboard(selected):
    rows = [[button(('✅ ' if g in selected else '▫️ ') + name, f'wallet_bonus_pick_{g}')]
            for g, name in GATEWAYS.items()]
    rows += [[button('انتخاب هر چهار درگاه', 'wallet_bonus_all')],
             [button('ثبت کمپین', 'wallet_bonus_save'), button('انصراف', 'wallet_bonus_menu')]]
    return keyboard(rows)


@admin_required
async def terms(message: types.Message, state: FSMContext):
    value = ''.join(str(decimal(c)) if c.isdecimal() else c for c in (message.text or ''))
    now = datetime.now(UTC)
    try:
        start_text, end_text, minimum_text, percent_text = [line.strip() for line in value.strip().splitlines()]
        starts = now if start_text == 'همین حالا' else parse_time(start_text)
        ends = parse_time(end_text)
        minimum = int(minimum_text.replace(',', '').replace('٬', ''))
        percent = int(percent_text)
        if ends <= max(starts, now) or not 0 <= minimum <= (2**63 - 1) // 100 or not 1 <= percent <= 100:
            raise ValueError
    except ValueError:
        await message.answer('ورودی معتبر نیست. چهار خط را طبق نمونه وارد کنید و پایان را در آینده بگذارید.')
        return
    await state.update_data(starts=starts.isoformat(), ends=ends.isoformat(), minimum=minimum, percent=percent,
                            selected=list(GATEWAYS))
    await state.set_state(WalletBonusSetup.gateways)
    await message.answer(
        f'{local_time(max(starts, now))} تا {local_time(ends)} · {percent}٪ پاداش برای شارژ بیشتر از '
        f'{minimum:,} تومان\nدرگاه‌های مشمول را انتخاب کنید.',
        reply_markup=gateway_keyboard(GATEWAYS),
    )


@admin_required
async def pick(callback: types.CallbackQuery, state: FSMContext):
    selected = set((await state.get_data())['selected'])
    if callback.data == 'wallet_bonus_all':
        selected = set(GATEWAYS)
    else:
        gateway = callback.data.removeprefix('wallet_bonus_pick_')
        if gateway not in GATEWAYS:
            await callback.answer()
            return
        selected.symmetric_difference_update({gateway})
    values = [g for g in GATEWAYS if g in selected]
    if values != (await state.get_data())['selected']:
        await state.update_data(selected=values)
        await callback.message.edit_reply_markup(reply_markup=gateway_keyboard(values))
    await callback.answer()


@admin_required
async def save(callback: types.CallbackQuery, db, state: FSMContext):
    data = await state.get_data()
    if not data['selected']:
        await callback.answer('حداقل یک درگاه انتخاب کنید.', show_alert=True)
        return
    # Serialize competing admin submissions on the production database.
    if db.get_bind().dialect.name == 'postgresql':
        await db.execute(text('SELECT pg_advisory_xact_lock(145, 1)'))
    elif db.get_bind().dialect.name == 'sqlite':
        await db.execute(text('UPDATE wallet_bonus_campaigns SET percent = percent WHERE 0'))
    starts = max(datetime.now(UTC), datetime.fromisoformat(data['starts']))
    ends = datetime.fromisoformat(data['ends'])
    overlap = await db.scalar(select(WalletBonusCampaign.id).where(
        WalletBonusCampaign.starts_at < ends, WalletBonusCampaign.ends_at > starts,
    ).limit(1))
    if ends <= starts or overlap is not None:
        await db.rollback()
        await callback.answer('بازه پایان یافته یا با کمپین دیگری تداخل دارد.', show_alert=True)
        return
    db.add(WalletBonusCampaign(starts_at=starts, ends_at=ends, minimum_kopeks=data['minimum'] * 100,
                               percent=data['percent'], gateways=data['selected']))
    await db.commit()
    await state.clear()
    await callback.message.edit_text('کمپین پاداش شارژ ثبت شد.', reply_markup=keyboard([
        [button('مشاهدهٔ کمپین‌ها', 'wallet_bonus_menu')],
    ]))
    await callback.answer()


def register_handlers(dp: Dispatcher):
    dp.callback_query.register(menu, F.data == 'wallet_bonus_menu')
    dp.callback_query.register(start, F.data == 'wallet_bonus_new')
    dp.message.register(terms, WalletBonusSetup.terms)
    dp.callback_query.register(pick, WalletBonusSetup.gateways,
                               F.data.startswith('wallet_bonus_pick_') | (F.data == 'wallet_bonus_all'))
    dp.callback_query.register(save, WalletBonusSetup.gateways, F.data == 'wallet_bonus_save')
