"""Display helpers for built-in contest templates."""

from app.localization.texts import get_texts


_BUILTIN_NAMES = {
    'quest_buttons': 'Квест-кнопки',
    'lock_hack': 'Кнопочный взлом',
    'letter_cipher': 'Шифр букв',
    'server_lottery': 'Сервер-лотерея',
    'blitz_reaction': 'Блиц-реакция',
    'emoji_guess': 'Угадай сервис по эмодзи',
    'anagram': 'Анаграмма дня',
}


_BUILTIN_DESCRIPTIONS = {
    'quest_buttons': 'Найди секретную кнопку 3×3',
    'lock_hack': 'Найди взломанную кнопку среди 20 замков',
    'letter_cipher': 'Расшифруй слово по номерам',
    'server_lottery': 'Угадай доступный сервер',
    'blitz_reaction': 'Нажми кнопку за 10 секунд',
    'emoji_guess': 'Определи сервис по эмодзи',
    'anagram': 'Собери слово из букв',
}

def contest_display_name(template, language: str) -> str:
    name = template.name or ''
    slug = getattr(template, 'slug', '') or ''
    if language == 'fa' and _BUILTIN_NAMES.get(slug) == name:
        return get_texts('fa').t(f'CONTEST_TEMPLATE_{slug.upper()}_NAME', name)
    return name


def contest_prize_display(prize_type: str | None, value: str | None, language: str) -> tuple[str, str]:
    kind = prize_type or 'days'
    value = value or '1'
    if language != 'fa':
        return kind, value
    texts = get_texts('fa')
    keys = {'days': 'DAYS', 'balance': 'BALANCE', 'custom': 'CUSTOM'}
    label = texts.t('CONTEST_PRIZE_TYPE_' + keys.get(kind, 'UNKNOWN'), '')
    if kind == 'balance' and str(value).isdigit():
        value = texts.format_price(int(value), round_kopeks=False)
    return label, str(value)


def contest_display_description(template, language: str) -> str | None:
    description = template.description
    slug = getattr(template, 'slug', '') or ''
    if language == 'fa' and description and _BUILTIN_DESCRIPTIONS.get(slug) == description:
        return get_texts('fa').t(f'CONTEST_TEMPLATE_{slug.upper()}_DESC', description)
    return description
