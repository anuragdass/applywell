from datetime import UTC, datetime
from uuid import uuid4

import phonenumbers
import pytest

from applywell.schemas.profile import Basics, BasicsForm, ConfirmedFact, Phone
from applywell.services.countries import dialing_codes
from applywell.web.basics_form import (
    CHOOSE_COUNTRY,
    CHOOSE_MARKET,
    CHOOSE_PHONE_CODE,
    MISSING,
    TOO_LONG,
    UNREADABLE_PHONE,
    UNUSABLE,
    WRONG_INTERNATIONAL_PHONE,
    check_basics,
    filled_form,
)
from applywell.web.refused_form import RefusedForm

VALID = {
    "full_name": "Asha Testwell",
    "country": "IN",
    "city": "Pune",
    "phone_code": "IN",
    "phone": "98765 43210",
    "markets": ("us",),
}


def check(**changes: object) -> Basics | RefusedForm:
    return check_basics(BasicsForm.model_validate(VALID | changes))


def errors(**changes: object) -> dict[str, tuple[str, ...]]:
    checked = check(**changes)
    assert isinstance(checked, RefusedForm)
    return checked.errors


@pytest.mark.parametrize("name", ["आशा शर्मा", "José Núñez-O'Brien", "Sukarno", "Ng"])
def test_names_and_cities_in_any_script_are_accepted(name: str) -> None:
    checked = check(full_name=name, city=name)

    assert isinstance(checked, Basics)
    assert (checked.full_name.name, checked.residence.city) == (name, name)


def test_a_state_or_region_is_kept_and_may_be_left_out() -> None:
    with_region, without = check(region=" Maharashtra "), check(region="  ")

    assert isinstance(with_region, Basics)
    assert isinstance(without, Basics)
    assert with_region.residence.region == "Maharashtra"
    assert without.residence.region is None


@pytest.mark.parametrize(
    ("phone_code", "written", "stored"),
    [
        ("US", "(212) 736-5000", "+12127365000"),
        ("US", "+1 212 736 5000", "+12127365000"),
        ("US", "90123 45678", "+19012345678"),
        ("IN", "90123 45678", "+919012345678"),
        ("IN", "212 736 5000", "+912127365000"),
        ("US", "212 736 5000", "+12127365000"),
        ("IN", "098765 43210", "+919876543210"),
        ("IN", "९८७६५४३२१०", "+919876543210"),
        ("US", "+91 98765 43210", "+919876543210"),
        ("", "+91 98765 43210", "+919876543210"),
        ("ZZ", "+44 20 7946 0958", "+442079460958"),
        ("GB", "020 7946 0958", "+442079460958"),
    ],
)
def test_a_number_is_read_with_the_chosen_code_unless_it_starts_with_plus(
    phone_code: str, written: str, stored: str
) -> None:
    checked = check(country="US", phone_code=phone_code, phone=written)

    assert isinstance(checked, Basics)
    assert checked.phone.number == stored


@pytest.mark.parametrize("phone_code", ["", "ZZ", "AQ", "XK", "in"])
def test_a_national_number_needs_a_code_from_the_list(phone_code: str) -> None:
    assert errors(phone_code=phone_code) == {"phone_code": (CHOOSE_PHONE_CODE,)}


def test_the_country_of_residence_may_be_written_in_lower_case() -> None:
    checked = check(country="in")

    assert isinstance(checked, Basics)
    assert checked.residence.country == "IN"


def saved_phone(number: str) -> BasicsForm:
    now = datetime.now(UTC)
    fact = ConfirmedFact(
        id=uuid4(),
        value=Phone(number=number),
        source="user",
        evidence=None,
        doubts=(),
        confirmed_at=now,
        created_at=now,
        updated_at=now,
    )
    return filled_form((fact,))


@pytest.mark.parametrize("region", list(dialing_codes()))
def test_a_saved_number_of_any_country_is_shown_as_its_code_and_national_number(
    region: str,
) -> None:
    example = phonenumbers.example_number_for_type(region, phonenumbers.PhoneNumberType.MOBILE)
    assert example
    stored = phonenumbers.format_number(example, phonenumbers.PhoneNumberFormat.E164)

    shown = saved_phone(stored)
    checked = check(phone_code=shown.phone_code, phone=shown.phone)

    # Countries that share a dialling code may be shown as the larger of them.
    assert phonenumbers.country_code_for_region(shown.phone_code) == example.country_code
    assert not shown.phone.startswith("+")
    assert isinstance(checked, Basics)
    assert checked.phone.number == stored


def test_a_number_that_belongs_to_no_country_is_shown_whole() -> None:
    shown = saved_phone("+80012345678")

    assert (shown.phone_code, shown.phone) == ("", "+800 1234 5678")


def test_every_problem_is_reported_at_once_in_screen_order() -> None:
    checked = check_basics(BasicsForm())

    assert isinstance(checked, RefusedForm)
    assert list(checked.errors) == [name for name in BasicsForm.model_fields if name != "region"]
    assert checked.errors == {
        "full_name": (MISSING["full_name"],),
        "country": (CHOOSE_COUNTRY,),
        "city": (MISSING["city"],),
        "phone_code": (CHOOSE_PHONE_CODE,),
        "phone": (MISSING["phone"],),
        "markets": (CHOOSE_MARKET,),
    }


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"full_name": "   "}, {"full_name": (MISSING["full_name"],)}),
        ({"full_name": "1234"}, {"full_name": (UNUSABLE["full_name"],)}),
        ({"full_name": "A\x00B"}, {"full_name": (UNUSABLE["full_name"],)}),
        ({"full_name": "a" * 201}, {"full_name": (TOO_LONG["full_name"],)}),
        ({"full_name": "a" * 5000}, {"full_name": (TOO_LONG["full_name"],)}),
        ({"city": "a" * 101}, {"city": (TOO_LONG["city"],)}),
        ({"city": "a" * 5000}, {"city": (TOO_LONG["city"],)}),
        ({"city": " \u200b "}, {"city": (UNUSABLE["city"],)}),
        ({"region": "a" * 101}, {"region": (TOO_LONG["region"],)}),
        ({"region": "1234"}, {"region": (UNUSABLE["region"],)}),
        ({"country": "ZZ"}, {"country": (CHOOSE_COUNTRY,)}),
        ({"country": "<script>"}, {"country": (CHOOSE_COUNTRY,)}),
        ({"markets": ("mars",)}, {"markets": (CHOOSE_MARKET,)}),
        ({"markets": ("us", "mars")}, {"markets": (CHOOSE_MARKET,)}),
        (
            {"phone_code": "", "phone": "1" * 40},
            {
                "phone_code": (CHOOSE_PHONE_CODE,),
                "phone": (UNREADABLE_PHONE,),
            },
        ),
        (
            {"phone_code": "", "phone": "call me"},
            {
                "phone_code": (CHOOSE_PHONE_CODE,),
                "phone": (UNREADABLE_PHONE,),
            },
        ),
        ({"phone": "+91 call"}, {"phone": (UNREADABLE_PHONE,)}),
        ({"phone": "+999 123"}, {"phone": (WRONG_INTERNATIONAL_PHONE,)}),
    ],
)
def test_each_problem_has_plain_words_at_its_own_field(
    changes: dict[str, object], expected: dict[str, tuple[str, ...]]
) -> None:
    assert errors(**changes) == expected


@pytest.mark.parametrize(
    ("phone_code", "written", "label", "example"),
    [
        ("US", "98765 43210", "United States (+1)", "(201) 555-0123"),
        ("IN", "12345", "India (+91)", "081234 56789"),
    ],
)
def test_a_refused_number_is_answered_with_the_chosen_code_and_its_example(
    phone_code: str, written: str, label: str, example: str
) -> None:
    [message] = errors(phone_code=phone_code, phone=written)["phone"]

    assert f"with the code {label}, where one looks like {example}." in message
    assert "start with + and the country code" in message


@pytest.mark.parametrize(
    ("phone_code", "example"), [("GB", "07400 123456"), ("IN", "081234 56789")]
)
def test_what_cannot_be_read_is_answered_with_an_example_of_the_chosen_code(
    phone_code: str, example: str
) -> None:
    [message] = errors(phone_code=phone_code, phone="call me")["phone"]

    assert f"such as {example}," in message


def test_without_a_code_a_national_number_is_not_judged() -> None:
    assert errors(phone_code="", phone="12345") == {"phone_code": (CHOOSE_PHONE_CODE,)}
