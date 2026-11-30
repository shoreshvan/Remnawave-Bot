import pytest
from fastapi import HTTPException

from app.cabinet.routes.admin_menu_layout import ButtonConfig, RowConfig, _validate_update_payload
from tests.fixtures.persian import persian  # noqa: F401


def button(**values):
    return ButtonConfig.model_construct(**{'id': 'custom_x', 'type': 'custom', 'style': 'primary',
                                           'labels': {}, 'url': 'https://example.com', 'open_in': 'external',
                                           'enabled': True, 'icon_custom_emoji_id': '', **values})


def row(*buttons):
    return RowConfig.model_construct(id='row_1', max_per_row=2, buttons=list(buttons))


@pytest.mark.parametrize(('rows', 'fragment'), [
    ([row(button(), button())], 'تکراری'),
    ([row(button(id='unknown', type='builtin'))], 'بخش داخلی'),
    ([row(button(id='bad'))], 'custom_'),
    ([row(button(url='ftp://example.com'))], 'نشانی'),
    ([row(button(url='http://example.com', open_in='webapp'))], 'وب‌اپ'),
    ([row(button(style='bad'))], 'سبک'),
    ([row(button(labels={'bad': 'label'}))], 'زبان'),
    ([row(button(labels={'fa': 123}))], 'باید متن باشد'),
    ([row(button(labels={'fa': 'x' * 101}))], '۱۰۰'),
])
def test_invalid_menu_configuration_uses_persian(persian, rows, fragment):
    with pytest.raises(HTTPException) as exc:
        _validate_update_payload(rows, 'fa')
    detail = exc.value.detail
    if fragment == '۱۰۰':
        assert '100' in detail
    else:
        assert fragment in detail
    assert exc.value.status_code == 400
