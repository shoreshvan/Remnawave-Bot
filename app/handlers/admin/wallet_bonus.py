from datetime import UTC, datetime
from html import escape
from unicodedata import decimal

from aiogram import Dispatcher, F, types
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from sqlalchemy import select

from app.database.models import WalletBonusCampaign
from app.services.wallet_bonus import GATEWAYS, WalletCampaignConflict, create_wallet_campaign, delete_wallet_campaign
from app.utils.decorators import admin_required
from app.utils.timezone import get_local_timezone


class WalletBonusSetup(StatesGroup):
    name = State()
    starts = State()
    ends = State()
    minimum = State()
    percent = State()
    review = State()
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
    actions = []
    for campaign in campaigns:
        title = campaign.name or 'پاداش کیف پول'
        actions.append([button(f'ویرایش {title}', f'wallet_edit_{campaign.id}'),
                        button(f'حذف {title}', f'wallet_remove_{campaign.id}')])
        names = '، '.join(GATEWAYS[g] for g in campaign.gateways)
        lines.append(
            f'{escape(campaign.name or "پاداش کیف پول")}\n'
            f'{local_time(campaign.starts_at)} تا {local_time(campaign.ends_at)}\n'
            f'{campaign.percent}٪ پاداش · حداقل مبلغ شارژ {campaign.minimum_kopeks // 100:,} تومان · {names}'
        )
    if len(lines) == 1:
        lines.append('کمپین فعال یا زمان‌بندی‌شده‌ای وجود ندارد.')
    await callback.message.edit_text('\n\n'.join(lines), reply_markup=keyboard([
        *actions,
        [button('تعریف کمپین', 'wallet_bonus_new')], [button('بازگشت', 'admin_campaigns')],
    ]))
    await callback.answer()


@admin_required
async def start(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    if callback.data.startswith('wallet_edit_'):
        await state.update_data(campaign_id=int(callback.data.rsplit('_', 1)[1]))
    await state.set_state(WalletBonusSetup.name)
    await callback.message.edit_text('نام کمپین را بنویسید. این نام در تاریخچهٔ پاداش کاربر دیده می‌شود.',
                                     reply_markup=cancel_keyboard())
    await callback.answer()


def cancel_keyboard():
    return keyboard([[button('انصراف', 'wallet_bonus_menu')]])


@admin_required
async def remove(callback: types.CallbackQuery, db, state: FSMContext):
    campaign_id = int(callback.data.rsplit('_', 1)[1])
    campaign = await db.get(WalletBonusCampaign, campaign_id)
    if campaign is None or campaign.ends_at <= datetime.now(UTC):
        await callback.answer('کمپین پایان یافته یا حذف شده است.', show_alert=True)
        return
    if callback.data.startswith('wallet_remove_'):
        await callback.message.edit_text(
            f'کمپین «{escape(campaign.name or "پاداش کیف پول")}» حذف شود؟ پاداش‌های قبلی محفوظ می‌مانند.',
            reply_markup=keyboard([[button('تأیید حذف', f'wallet_delete_{campaign_id}'),
                                     button('انصراف', 'wallet_bonus_menu')]]))
        await callback.answer()
        return
    try:
        await delete_wallet_campaign(db, campaign_id)
    except WalletCampaignConflict as error:
        await callback.answer(str(error), show_alert=True)
        return
    await menu(callback, db, state)


@admin_required
async def name_step(message: types.Message, state: FSMContext):
    name = (message.text or '').strip()
    if not name or len(name) > 64 or len(name.splitlines()) != 1 or '\t' in name:
        await message.answer('یک نام تک‌خطی تا ۶۴ کاراکتر وارد کنید.')
        return
    await state.update_data(name=name)
    await state.set_state(WalletBonusSetup.starts)
    await message.answer(f'کمپین چه زمانی شروع شود؟ تاریخ و ساعت میلادی به وقت {get_local_timezone()} '
                         'وارد کنید (نمونه: 2027-01-15 18:00).', reply_markup=keyboard([
                             [button('همین حالا', 'wallet_bonus_now')], [button('انصراف', 'wallet_bonus_menu')],
                         ]))


async def ask_end(message, state, starts):
    await state.update_data(starts=starts.isoformat())
    await state.set_state(WalletBonusSetup.ends)
    await message.answer(f'تاریخ و ساعت پایان را به وقت {get_local_timezone()} وارد کنید. نمونه: 2027-01-15 22:00',
                         reply_markup=cancel_keyboard())


@admin_required
async def start_now(callback: types.CallbackQuery, state: FSMContext):
    await ask_end(callback.message, state, datetime.now(UTC))
    await callback.answer()


def numeric_input(message):
    return ''.join(str(decimal(c)) if c.isdecimal() else c for c in (message.text or '').strip())


@admin_required
async def start_step(message: types.Message, state: FSMContext):
    try:
        starts = parse_time(numeric_input(message))
    except ValueError:
        await message.answer('تاریخ و ساعت شروع را مانند 2027-01-15 18:00 وارد کنید.')
        return
    await ask_end(message, state, starts)


@admin_required
async def end_step(message: types.Message, state: FSMContext):
    data = await state.get_data()
    try:
        ends = parse_time(numeric_input(message))
        if ends <= max(datetime.now(UTC), datetime.fromisoformat(data['starts'])):
            raise ValueError
    except ValueError:
        await message.answer('پایان باید در آینده و بعد از شروع باشد. نمونه: 2027-01-15 22:00')
        return
    await state.update_data(ends=ends.isoformat())
    await state.set_state(WalletBonusSetup.minimum)
    await message.answer('حداقل مبلغ هر شارژ چند تومان باشد؟ خود این مبلغ هم مشمول پاداش است.', reply_markup=cancel_keyboard())


@admin_required
async def minimum_step(message: types.Message, state: FSMContext):
    value = numeric_input(message).replace('٬', '').replace(',', '')
    if not value.isdecimal() or len(value) > 17 or int(value) > (2**63 - 1) // 100:
        await message.answer('مبلغ را به تومان و به صورت عدد صحیح وارد کنید.')
        return
    await state.update_data(minimum=int(value))
    await state.set_state(WalletBonusSetup.percent)
    await message.answer('چند درصد پاداش داده شود؟ عددی بین ۱ تا ۱۰۰ وارد کنید.', reply_markup=cancel_keyboard())


@admin_required
async def percent_step(message: types.Message, state: FSMContext):
    value = numeric_input(message)
    if not value.isdecimal() or len(value) > 3 or not 1 <= int(value) <= 100:
        await message.answer('درصد پاداش باید عدد صحیحی بین ۱ تا ۱۰۰ باشد.')
        return
    await state.update_data(percent=int(value), selected=list(GATEWAYS))
    await state.set_state(WalletBonusSetup.gateways)
    await message.answer('درگاه‌های مشمول را انتخاب کنید.', reply_markup=gateway_keyboard(GATEWAYS))


def gateway_keyboard(selected):
    rows = [[button(('✅ ' if g in selected else '▫️ ') + name, f'wallet_bonus_pick_{g}')]
            for g, name in GATEWAYS.items()]
    rows += [[button('انتخاب هر چهار درگاه', 'wallet_bonus_all')],
             [button('مرور کمپین', 'wallet_bonus_review'), button('انصراف', 'wallet_bonus_menu')]]
    return keyboard(rows)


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
async def review(callback: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if not data['selected']:
        await callback.answer('حداقل یک درگاه انتخاب کنید.', show_alert=True)
        return
    starts = max(datetime.now(UTC), datetime.fromisoformat(data['starts']))
    ends = datetime.fromisoformat(data['ends'])
    names = '، '.join(GATEWAYS[g] for g in data['selected'])
    await state.set_state(WalletBonusSetup.review)
    await callback.message.edit_text(
        f'نام کمپین: {escape(data["name"])}\n'
        f'شروع: {local_time(starts)}\nپایان: {local_time(ends)} ({get_local_timezone()})\n'
        f'حداقل مبلغ شارژ {data["minimum"]:,} تومان · {data["percent"]}٪ پاداش\nدرگاه‌ها: {names}',
        reply_markup=keyboard([[button('تأیید و ثبت', 'wallet_bonus_save')],
                               [button('شروع دوباره', f'wallet_edit_{data["campaign_id"]}' if data.get('campaign_id')
                                       else 'wallet_bonus_new'), button('انصراف', 'wallet_bonus_menu')]]),
    )
    await callback.answer()


@admin_required
async def save(callback: types.CallbackQuery, db, state: FSMContext):
    data = await state.get_data()
    if not data['selected']:
        await callback.answer('حداقل یک درگاه انتخاب کنید.', show_alert=True)
        return
    try:
        await create_wallet_campaign(
            db, name=data['name'], starts_at=datetime.fromisoformat(data['starts']),
            ends_at=datetime.fromisoformat(data['ends']), minimum_toman=data['minimum'],
            percent=data['percent'], gateways=data['selected'], campaign_id=data.get('campaign_id'),
        )
    except WalletCampaignConflict as error:
        await callback.answer(str(error), show_alert=True)
        return
    await state.clear()
    await callback.message.edit_text('کمپین پاداش شارژ ثبت شد.', reply_markup=keyboard([
        [button('مشاهدهٔ کمپین‌ها', 'wallet_bonus_menu')],
    ]))
    await callback.answer()


def register_handlers(dp: Dispatcher):
    dp.callback_query.register(menu, F.data == 'wallet_bonus_menu')
    dp.callback_query.register(start, F.data == 'wallet_bonus_new')
    dp.callback_query.register(start, F.data.regexp(r'^wallet_edit_\d+$'))
    dp.callback_query.register(remove, F.data.regexp(r'^wallet_(remove|delete)_\d+$'))
    dp.message.register(name_step, WalletBonusSetup.name)
    dp.callback_query.register(start_now, WalletBonusSetup.starts, F.data == 'wallet_bonus_now')
    dp.message.register(start_step, WalletBonusSetup.starts)
    dp.message.register(end_step, WalletBonusSetup.ends)
    dp.message.register(minimum_step, WalletBonusSetup.minimum)
    dp.message.register(percent_step, WalletBonusSetup.percent)
    dp.callback_query.register(pick, WalletBonusSetup.gateways,
                               F.data.startswith('wallet_bonus_pick_') | (F.data == 'wallet_bonus_all'))
    dp.callback_query.register(review, WalletBonusSetup.gateways, F.data == 'wallet_bonus_review')
    dp.callback_query.register(save, WalletBonusSetup.review, F.data == 'wallet_bonus_save')
