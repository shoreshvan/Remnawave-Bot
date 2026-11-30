"""Persian subscription templates and renewal receipts use real catalog values."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.handlers.subscription import pricing, purchase
from app.handlers.subscription.common import hide_subscription_device_row
from tests.fixtures.persian import persian  # noqa: F401


@pytest.fixture
def subscription():
    return SimpleNamespace(
        id=7, is_trial=False, is_active=True, tariff_id=None, connected_squads=[],
        traffic_limit_gb=0, traffic_used_gb=0, device_limit=2, autopay_enabled=False,
        end_date=datetime.now(UTC) + timedelta(days=30), subscription_url='',
        subscription_crypto_link='',
    )


@pytest.mark.parametrize('key', [
    'SUBSCRIPTION_INFO', 'SUBSCRIPTION_OVERVIEW_TEMPLATE',
    'SUBSCRIPTION_DAILY_OVERVIEW_TEMPLATE', 'SUBSCRIPTION_SETTINGS_OVERVIEW',
])
def test_optional_device_row_preserves_other_persian_content(persian, key):
    template = persian.t(key)
    result = hide_subscription_device_row(template)
    assert 'دستگاه‌ها' not in result
    assert '{devices_used}' not in result
    for line in template.splitlines():
        if 'دستگاه‌ها' not in line:
            assert line in result


@pytest.mark.asyncio
@pytest.mark.parametrize('balance', [100025, 300075])
async def test_simple_purchase_defaults_to_persian_and_shows_exact_amount(persian, monkeypatch, balance):
    from app.database.crud import subscription as subscription_crud

    monkeypatch.setattr(purchase.settings, 'SIMPLE_SUBSCRIPTION_ENABLED', True)
    monkeypatch.setattr(type(purchase.settings), 'is_multi_tariff_enabled', lambda self: False)
    monkeypatch.setattr(type(purchase.settings), 'is_tariffs_mode', lambda self: False)
    monkeypatch.setattr(type(purchase.settings), 'is_devices_selection_enabled', lambda self: False)
    monkeypatch.setattr(subscription_crud, 'get_subscription_by_user_id', AsyncMock(return_value=None))
    monkeypatch.setattr(purchase, 'resolve_simple_subscription_device_limit', lambda: 1)
    monkeypatch.setattr(purchase, '_calculate_simple_subscription_price', AsyncMock(return_value=(200050, {})))
    keyboard = MagicMock(return_value=None)
    monkeypatch.setattr(purchase, '_get_simple_subscription_payment_keyboard', keyboard)
    callback = SimpleNamespace(message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
    user = SimpleNamespace(id=1, language=None, balance_kopeks=balance, restriction_subscription=False)
    await purchase.handle_simple_subscription_purchase(callback, AsyncMock(), user, AsyncMock())
    text = callback.message.edit_text.await_args.args[0]
    assert '2,000.5 تومان' in text
    assert purchase.settings.format_price(balance, round_kopeks=False) in text
    assert '₽' not in text
    if balance < 200050:
        keyboard.assert_called_once_with('fa')


@pytest.mark.asyncio
async def test_subscription_menu_without_language_is_persian(persian, monkeypatch):
    monkeypatch.setattr(type(purchase.settings), 'is_multi_tariff_enabled', lambda self: False)
    keyboard = MagicMock(return_value=None)
    monkeypatch.setattr(purchase, 'get_subscription_keyboard', keyboard)
    callback = SimpleNamespace(message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
    user = SimpleNamespace(language=None, subscription=None)
    await purchase.show_subscription_info(callback, user, SimpleNamespace(refresh=AsyncMock()))
    assert callback.message.edit_text.await_args.args[0] == persian.SUBSCRIPTION_NONE
    assert keyboard.call_args.args[0] == 'fa'


@pytest.mark.asyncio
async def test_disabled_trial_without_language_is_persian(persian, monkeypatch):
    monkeypatch.setattr(purchase.settings, 'TRIAL_DURATION_DAYS', 0)
    keyboard = MagicMock(return_value=None)
    monkeypatch.setattr(purchase, 'get_back_keyboard', keyboard)
    callback = SimpleNamespace(message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
    await purchase.show_trial_offer(callback, SimpleNamespace(language=None), AsyncMock())
    assert callback.message.edit_text.await_args.args[0] == persian.t('TRIAL_DISABLED_FOR_USER_TYPE')
    keyboard.assert_called_once_with('fa')


@pytest.mark.asyncio
async def test_paid_trial_without_language_uses_persian_keyboard_and_exact_price(persian, monkeypatch):
    from app.services import trial_activation_service

    monkeypatch.setattr(purchase.settings, 'TRIAL_DURATION_DAYS', 3)
    monkeypatch.setattr(type(purchase.settings), 'is_trial_disabled_for_user', lambda self, auth: False)
    monkeypatch.setattr(type(purchase.settings), 'is_tariffs_mode', lambda self: False)
    monkeypatch.setattr(trial_activation_service, 'get_trial_activation_charge_amount', lambda: 200050)
    keyboard = MagicMock(return_value=None)
    monkeypatch.setattr(purchase, '_get_trial_payment_keyboard', keyboard)
    callback = SimpleNamespace(message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
    user = SimpleNamespace(language=None, balance_kopeks=100025, restriction_subscription=False,
                           auth_type='telegram', is_trial_already_used=lambda: False)
    await purchase.activate_trial(callback, user, AsyncMock())
    text = callback.message.edit_text.await_args.args[0]
    assert '2,000.5 تومان' in text and '1,000.25 تومان' in text
    assert 'اشتراک' in text and '₽' not in text
    keyboard.assert_called_once_with('fa', False)


@pytest.mark.asyncio
@pytest.mark.parametrize('handler', [purchase.handle_trial_pay_with_balance, purchase.handle_trial_payment_method])
async def test_used_trial_payment_without_language_is_persian(persian, monkeypatch, handler):
    keyboard = MagicMock(return_value=None)
    monkeypatch.setattr(purchase, 'get_back_keyboard', keyboard)
    callback = SimpleNamespace(message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
    user = SimpleNamespace(language=None, is_trial_already_used=lambda: True)
    await handler(callback, user, AsyncMock())
    assert callback.message.edit_text.await_args.args[0] == persian.TRIAL_ALREADY_USED
    keyboard.assert_called_once_with('fa')


@pytest.mark.asyncio
async def test_trial_balance_shortfall_without_language_is_persian(persian, monkeypatch):
    from app.services import trial_activation_service

    monkeypatch.setattr(trial_activation_service, 'get_trial_activation_charge_amount', lambda: 200050)
    callback = SimpleNamespace(answer=AsyncMock())
    user = SimpleNamespace(language=None, balance_kopeks=100025, is_trial_already_used=lambda: False)
    await purchase.handle_trial_pay_with_balance(callback, user, AsyncMock())
    text = callback.answer.await_args.args[0]
    assert 'موجودی' in text and '1,000.25 تومان' in text and '₽' not in text


@pytest.mark.asyncio
async def test_period_selection_without_language_uses_persian(persian, monkeypatch):
    monkeypatch.setattr(type(purchase.settings), 'is_tariffs_mode', lambda self: False)
    monkeypatch.setattr(purchase, '_build_subscription_period_prompt', AsyncMock(return_value='دوره را انتخاب کنید'))
    edit = AsyncMock()
    monkeypatch.setattr(purchase, '_edit_message_text_or_caption', edit)
    keyboard = MagicMock(return_value=None)
    monkeypatch.setattr(purchase, 'get_subscription_period_keyboard', keyboard)
    callback = SimpleNamespace(message=SimpleNamespace(), answer=AsyncMock())
    user = SimpleNamespace(language=None, subscription=None)
    await purchase.start_subscription_purchase(callback, AsyncMock(), user, AsyncMock())
    keyboard.assert_called_once_with('fa', user)
    assert edit.await_args.args[1] == 'دوره را انتخاب کنید'


@pytest.mark.asyncio
async def test_period_selection_without_language_uses_persian_traffic_keyboard(persian, monkeypatch):
    monkeypatch.setattr(type(purchase.settings), 'get_available_subscription_periods', lambda self: [30])
    monkeypatch.setattr(type(purchase.settings), 'is_traffic_fixed', lambda self: False)
    monkeypatch.setattr(type(purchase.settings), 'is_traffic_selectable', lambda self: True)
    monkeypatch.setattr(type(purchase.settings), 'get_traffic_packages', lambda self: [{'enabled': True}])
    monkeypatch.setattr(purchase.pricing_engine, 'calculate_classic_new_subscription_price',
                        AsyncMock(return_value=SimpleNamespace(final_total=200050)))
    keyboard = MagicMock(return_value=None)
    monkeypatch.setattr(purchase, 'get_traffic_packages_keyboard', keyboard)
    callback = SimpleNamespace(data='period_30', message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
    state = SimpleNamespace(get_data=AsyncMock(return_value={}), set_data=AsyncMock(), set_state=AsyncMock())
    await purchase.select_period(callback, state, SimpleNamespace(language=None), AsyncMock())
    assert callback.message.edit_text.await_args.args[0] == persian.SELECT_TRAFFIC
    keyboard.assert_called_once_with('fa')
    assert state.set_data.await_args.args[0]['total_price'] == 200050


@pytest.mark.asyncio
async def test_invalid_device_selection_without_language_is_persian(persian, monkeypatch):
    monkeypatch.setattr(type(purchase.settings), 'is_devices_selection_enabled', lambda self: True)
    callback = SimpleNamespace(data='devices_invalid', answer=AsyncMock())
    await purchase.select_devices(callback, AsyncMock(), SimpleNamespace(language=None), AsyncMock())
    callback.answer.assert_awaited_once_with(persian.t('DEVICES_INVALID_COUNT'), show_alert=True)


@pytest.mark.asyncio
async def test_missing_saved_cart_without_language_is_persian(persian, monkeypatch):
    monkeypatch.setattr(purchase.user_cart_service, 'get_user_cart', AsyncMock(return_value=None))
    callback = SimpleNamespace(answer=AsyncMock())
    await purchase.return_to_saved_cart(callback, AsyncMock(), SimpleNamespace(id=1, language=None), AsyncMock())
    callback.answer.assert_awaited_once_with(persian.t('SUBSCRIPTION_UI_CART_NOT_FOUND'), show_alert=True)


@pytest.mark.asyncio
async def test_restricted_purchase_without_language_is_persian(persian, monkeypatch):
    monkeypatch.setattr(type(purchase.settings), 'get_support_contact_url', lambda self: None)
    callback = SimpleNamespace(message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
    user = SimpleNamespace(language=None, restriction_subscription=True, restriction_reason=None)
    await purchase.confirm_purchase(callback, AsyncMock(), user, AsyncMock())
    text = callback.message.edit_text.await_args.args[0]
    assert persian.t('SUBSCRIPTION_UI_ADMIN_RESTRICTION_REASON') in text
    assert 'محدود' in text


@pytest.mark.asyncio
async def test_renewal_confirmation_missing_data_without_language_is_persian(persian):
    callback = SimpleNamespace(data=None, answer=AsyncMock())
    await purchase.confirm_extend_subscription(callback, SimpleNamespace(language=None), AsyncMock())
    callback.answer.assert_awaited_once_with(persian.t('SUBSCRIPTION_UI_DATA_ERROR'), show_alert=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('has_draft', [False, True])
async def test_resume_checkout_without_language_is_persian(persian, monkeypatch, has_draft):
    draft = {'period_days': 30} if has_draft else None
    monkeypatch.setattr(purchase, 'get_subscription_checkout_draft', AsyncMock(return_value=draft))
    monkeypatch.setattr(purchase, 'save_subscription_checkout_draft', AsyncMock())
    summary = AsyncMock(return_value=('خلاصه سفارش', draft))
    monkeypatch.setattr(purchase, '_prepare_subscription_summary', summary)
    keyboard = MagicMock(return_value=None)
    monkeypatch.setattr(purchase, 'get_subscription_confirm_keyboard', keyboard)
    callback = SimpleNamespace(message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
    await purchase.resume_subscription_checkout(callback, AsyncMock(), SimpleNamespace(id=1, language=None))
    if has_draft:
        assert summary.await_args.args[2].language == 'fa'
        keyboard.assert_called_once_with('fa')
        assert callback.message.edit_text.await_args.args[0] == 'خلاصه سفارش'
    else:
        callback.answer.assert_awaited_once_with(persian.NO_SAVED_SUBSCRIPTION_ORDER, show_alert=True)


@pytest.mark.asyncio
async def test_subscription_settings_without_language_are_persian(persian, monkeypatch):
    monkeypatch.setattr(type(purchase.settings), 'is_multi_tariff_enabled', lambda self: True)
    callback = SimpleNamespace(message=SimpleNamespace(), answer=AsyncMock())
    await purchase.handle_subscription_settings(callback, SimpleNamespace(language=None), AsyncMock())
    callback.answer.assert_awaited_once_with(persian.t('SUBSCRIPTION_UI_SETTINGS_MY_SUBSCRIPTIONS'), show_alert=True)


@pytest.mark.asyncio
async def test_renewal_confirmation_shortfall_without_language_is_persian(persian, subscription, monkeypatch):
    from app.database.crud import user as user_crud
    from app.services.pricing_engine import pricing_engine

    user = SimpleNamespace(id=1, language=None, balance_kopeks=100025, subscription=subscription)
    monkeypatch.setattr(type(purchase.settings), 'is_tariffs_mode', lambda self: False)
    monkeypatch.setattr(type(purchase.settings), 'is_multi_tariff_enabled', lambda self: False)
    monkeypatch.setattr(type(purchase.settings), 'get_available_renewal_periods', lambda self: [30])
    monkeypatch.setattr(user_crud, 'lock_user_for_pricing', AsyncMock(return_value=user))
    price = SimpleNamespace(final_total=200050, promo_offer_discount=0, breakdown={}, base_price=200050,
                            servers_price=0, traffic_price=0, devices_price=0, promo_group_discount=0)
    monkeypatch.setattr(pricing_engine, 'calculate_renewal_price', AsyncMock(return_value=price))
    monkeypatch.setattr(purchase.user_cart_service, 'save_user_cart', AsyncMock())
    keyboard = MagicMock(return_value=None)
    monkeypatch.setattr(purchase, 'get_insufficient_balance_keyboard', keyboard)
    callback = SimpleNamespace(data='extend_confirm_30', message=SimpleNamespace(edit_text=AsyncMock()),
                               answer=AsyncMock())
    await purchase.confirm_extend_subscription(callback, user, AsyncMock())
    text = callback.message.edit_text.await_args.args[0]
    assert '2,000.5 تومان' in text and '1,000.25 تومان' in text and '₽' not in text
    assert keyboard.call_args.args[0] == 'fa'


@pytest.mark.asyncio
@pytest.mark.parametrize('enabled', [False, True])
@pytest.mark.parametrize('surface', ['info', 'settings'])
async def test_actual_persian_device_visibility(persian, subscription, monkeypatch, enabled, surface):
    user = SimpleNamespace(id=1, language='fa', subscription=subscription)
    monkeypatch.setattr(type(purchase.settings), 'is_devices_selection_enabled', lambda self: enabled)
    monkeypatch.setattr(type(purchase.settings), 'is_multi_tariff_enabled', lambda self: False)
    for module in (purchase, pricing):
        monkeypatch.setattr(module, 'get_current_devices_count', AsyncMock(return_value=1))
    if surface == 'info':
        monkeypatch.setattr(pricing, '_get_countries_info', AsyncMock(return_value=[]))
        monkeypatch.setattr(pricing, 'get_subscription_cost', AsyncMock(return_value=0))
        text = await pricing.get_subscription_info_text(subscription, persian, user, AsyncMock())
    else:
        monkeypatch.setattr(purchase, '_should_show_countries_management', AsyncMock(return_value=False))
        monkeypatch.setattr(purchase, '_legacy_subscription', lambda sub: False)
        monkeypatch.setattr(purchase, 'get_updated_subscription_settings_keyboard', lambda *a, **k: None)
        callback = SimpleNamespace(answer=AsyncMock(), message=SimpleNamespace(edit_text=AsyncMock()))
        await purchase.handle_subscription_settings(callback, user, AsyncMock())
        text = callback.message.edit_text.await_args.args[0]
    assert ('دستگاه‌ها' in text) == enabled
    assert ('1 / 2' in text) == enabled
    assert 'ترافیک' in text
    assert '{' not in text


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['insufficient', 'refund', 'success'])
@pytest.mark.parametrize('language', ['fa', None])
async def test_renewal_cart_receipt_and_refund(persian, subscription, monkeypatch, outcome, language):
    from app.database.crud import transaction as transaction_crud, user as user_crud
    from app.utils import promo_offer

    user = SimpleNamespace(id=1, telegram_id=1, language=language, balance_kopeks=0 if outcome == 'insufficient' else 50000)
    callback = SimpleNamespace(answer=AsyncMock(), message=SimpleNamespace(edit_text=AsyncMock()), bot=None)
    rows = MagicMock()
    rows.scalar_one.return_value = subscription
    db = SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock(), refresh=AsyncMock(), execute=AsyncMock(return_value=rows))
    debit, refund, transaction, cart = AsyncMock(return_value=True), AsyncMock(), AsyncMock(), AsyncMock()
    monkeypatch.setattr(user_crud, 'lock_user_for_pricing', AsyncMock(return_value=user))
    monkeypatch.setattr(user_crud, 'subtract_user_balance', debit)
    monkeypatch.setattr(user_crud, 'add_user_balance', refund)
    monkeypatch.setattr(transaction_crud, 'create_transaction', transaction)
    monkeypatch.setattr(transaction_crud, 'emit_transaction_side_effects', AsyncMock())
    monkeypatch.setattr('app.database.crud.subscription.extend_subscription', AsyncMock(return_value=subscription))
    monkeypatch.setattr(purchase, '_calculate_simple_subscription_price', AsyncMock(return_value=(25000, {})))
    monkeypatch.setattr(promo_offer, 'get_user_active_promo_discount_percent', lambda user: 0)
    monkeypatch.setattr(purchase.user_cart_service, 'save_user_cart', cart)
    monkeypatch.setattr(purchase.SubscriptionService, 'update_remnawave_user', AsyncMock(return_value=True))
    monkeypatch.setattr(purchase.AdminNotificationService, 'send_subscription_extension_notification', AsyncMock())
    insufficient_keyboard = MagicMock()
    back_keyboard = MagicMock()
    monkeypatch.setattr(purchase, 'get_insufficient_balance_keyboard', insufficient_keyboard)
    monkeypatch.setattr(purchase, 'get_back_keyboard', back_keyboard)
    if outcome == 'refund':
        db.commit.side_effect = RuntimeError('database unavailable')

    await purchase._extend_existing_subscription(callback, user, db, subscription, 30, 2, 0, '')

    description = 'تمدید اشتراک به مدت 30 روز'
    if outcome == 'insufficient':
        assert insufficient_keyboard.call_args.args[0] == 'fa'
        assert cart.await_args.args[1]['description'] == description
        assert cart.await_args.args[1]['total_price'] == 25000
        debit.assert_not_awaited()
    else:
        assert debit.await_args.args[2:4] == (25000, description)
        if outcome == 'refund':
            db.rollback.assert_awaited_once()
            refund.assert_not_awaited()
            assert callback.answer.await_args.args[0] == persian.t('SUBSCRIPTION_UI_RENEW_FAILED')
        else:
            assert back_keyboard.call_args.args[0] == 'fa'
            assert transaction.await_args.kwargs['description'] == description
            assert transaction.await_args.kwargs['amount_kopeks'] == 25000
            refund.assert_not_awaited()


@pytest.mark.asyncio
async def test_trial_charge_receives_persian_description(persian, monkeypatch):
    from app.database.crud import server_squad
    from app.services import trial_activation_service

    user = SimpleNamespace(
        id=42, language='fa', subscription=None, has_had_paid_subscription=False,
        restriction_subscription=False, auth_type='telegram', is_trial_already_used=lambda: False,
    )
    callback = SimpleNamespace(answer=AsyncMock(), message=SimpleNamespace(edit_text=AsyncMock()))
    monkeypatch.setattr(trial_activation_service, 'get_trial_activation_charge_amount', lambda: 0)
    monkeypatch.setattr(type(purchase.settings), 'is_trial_disabled_for_user', lambda self, auth: False)
    monkeypatch.setattr(type(purchase.settings), 'is_tariffs_mode', lambda self: False)
    monkeypatch.setattr(type(purchase.settings), 'is_devices_selection_enabled', lambda self: True)
    monkeypatch.setattr(server_squad, 'get_random_trial_squad_uuid', AsyncMock(return_value='squad'))
    monkeypatch.setattr(purchase, 'create_trial_subscription', AsyncMock(return_value=MagicMock()))
    charge = AsyncMock(side_effect=trial_activation_service.TrialPaymentInsufficientFunds(
        required_amount=15900, balance_amount=100,
    ))
    monkeypatch.setattr(purchase, 'charge_trial_activation_if_required', charge)
    monkeypatch.setattr(purchase, 'rollback_trial_subscription_activation', AsyncMock(return_value=True))
    await purchase.activate_trial(callback, user, AsyncMock())
    assert charge.await_args.kwargs['description'] == 'فعال‌سازی اشتراک آزمایشی از طریق ربات'
    assert purchase.settings.format_price(15900) in callback.message.edit_text.await_args.args[0]
