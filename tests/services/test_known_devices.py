import pytest
from pydantic import SecretStr

from applywell.services.known_devices import KnownDevices

EMAIL = "person@example.com"
DEVICES = KnownDevices(SecretStr("a" * 32))


def test_each_mark_names_its_own_device_for_its_own_account() -> None:
    laptop, phone = DEVICES.mark(EMAIL), DEVICES.mark(EMAIL)

    assert DEVICES.name(EMAIL, laptop) == DEVICES.name(EMAIL, laptop) is not None
    assert DEVICES.name(EMAIL, laptop) != DEVICES.name(EMAIL, phone)
    assert DEVICES.name("other@example.com", laptop) is None


@pytest.mark.parametrize("mark", ["", ".", "laptop", "laptop.signature", "läptop.\udcff"])
def test_what_was_not_given_out_names_no_device(mark: str) -> None:
    assert DEVICES.name(EMAIL, mark) is None


def test_a_mark_ends_with_the_key_it_was_made_with() -> None:
    assert KnownDevices(SecretStr("b" * 32)).name(EMAIL, DEVICES.mark(EMAIL)) is None
