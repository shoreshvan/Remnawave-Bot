"""Persian display of cabinet contest prizes and instructions."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.cabinet.routes import contests


@pytest.mark.asyncio
@pytest.mark.parametrize(('value', 'credited', 'display'), [
    ('2000', 200000, '2,000 تومان'),
    ('2000.5', 200050, '2,000.5 تومان'),
])
async def test_balance_prize_message_matches_amount_credited(monkeypatch, value, credited, display):
    user = SimpleNamespace(balance_kopeks=0)
    monkeypatch.setattr('app.database.crud.user.get_user_by_id', AsyncMock(return_value=user))
    monkeypatch.setattr('app.database.crud.user.lock_user_for_update', AsyncMock(return_value=user))
    db = AsyncMock()
    message = await contests._award_prize(db, 1, 'balance', value, 'fa')
    assert user.balance_kopeks == credited
    assert display in message and '₽' not in message


@pytest.mark.asyncio
async def test_missing_language_contest_instructions_are_persian(monkeypatch):
    subscription = SimpleNamespace(status='active')
    monkeypatch.setattr(contests, '_resolve_subscription_for_prize', AsyncMock(return_value=subscription))
    template = SimpleNamespace(slug=contests.GAME_BLITZ, is_enabled=True)
    monkeypatch.setattr(contests, 'get_active_rounds', AsyncMock(return_value=[
        SimpleNamespace(id=1, template=template, payload={})
    ]))
    monkeypatch.setattr(contests, 'get_attempt', AsyncMock(return_value=None))
    result = await contests.get_contest_game(1, SimpleNamespace(id=2, language=None), AsyncMock())
    assert 'دکمه' in result.instructions
    assert result.game_data['button_text'] == 'من اینجا هستم!'

@pytest.mark.asyncio
async def test_contest_list_translates_only_builtin_content(monkeypatch):
    subscription = SimpleNamespace(status='active')
    monkeypatch.setattr(contests, '_resolve_subscription_for_prize', AsyncMock(return_value=subscription))
    templates = [
        SimpleNamespace(slug='quest_buttons', name='Квест-кнопки', description='Найди секретную кнопку 3×3',
                        prize_type='days', prize_value='1', is_enabled=True),
        SimpleNamespace(slug='lock_hack', name='بازی ویژه', description='توضیح اختصاصی',
                        prize_type='days', prize_value='1', is_enabled=True),
    ]
    monkeypatch.setattr(contests, 'get_active_rounds', AsyncMock(return_value=[
        SimpleNamespace(id=i, template=template) for i, template in enumerate(templates, 1)
    ]))
    monkeypatch.setattr(contests, 'get_attempt', AsyncMock(return_value=None))
    result = await contests.get_contests(SimpleNamespace(id=5, language=None), AsyncMock())
    assert result[0].name == 'دکمه‌های جست‌وجو'
    assert result[0].description == 'دکمه مخفی ۳×۳ را پیدا کن'
    assert result[1].name == 'بازی ویژه'
    assert result[1].description == 'توضیح اختصاصی'
