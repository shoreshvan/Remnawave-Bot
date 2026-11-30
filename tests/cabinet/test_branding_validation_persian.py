import pytest

from app.cabinet.routes import branding
from tests.fixtures.persian import persian  # noqa: F401


@pytest.mark.parametrize(('data', 'key', 'args'), [
    ({str(i): i for i in range(21)}, 'CABINET_BRANDING_SETTINGS_MAX_KEYS', {'count': 20}),
    ({'x' * 51: 1}, 'CABINET_BRANDING_SETTINGS_KEY_INVALID', {}),
    ({'nested': {}}, 'CABINET_BRANDING_SETTINGS_NESTED_INVALID', {}),
    ({'name': 'x' * 201}, 'CABINET_BRANDING_SETTINGS_VALUE_TOO_LONG', {'count': 200}),
])
def test_animation_setting_validation_is_persian(persian, data, key, args):
    with pytest.raises(ValueError) as exc:
        branding._validate_settings(data)
    assert str(exc.value) == persian.t(key).format(**args)
