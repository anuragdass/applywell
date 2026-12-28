from collections.abc import Callable, Sequence
from typing import Final

import phonenumbers
from pydantic import ValidationError

from applywell.schemas.profile import (
    Basics,
    BasicsForm,
    ConfirmedFact,
    FullName,
    Market,
    Markets,
    Phone,
    Residence,
)
from applywell.schemas.profile_text import NAME_MAX_LENGTH, SHORT_NAME_MAX_LENGTH
from applywell.services.countries import dialing_codes
from applywell.web.refused_form import TOO_LONG_TYPES, RefusedForm

MARKET_NAMES: Final[dict[Market, str]] = {"us": "United States", "india": "India"}

CHOOSE_COUNTRY = "Choose the country you live in from the list."
CHOOSE_MARKET = "Choose at least one place to look for jobs."
CHOOSE_PHONE_CODE = "Choose the country code of your phone number."
MISSING = {
    "full_name": "Enter your full name.",
    "city": "Enter the city you live in.",
    "phone": "Enter your phone number.",
}
TOO_LONG = {
    "full_name": f"Use no more than {NAME_MAX_LENGTH} characters for your name.",
    "city": f"Use no more than {SHORT_NAME_MAX_LENGTH} characters for your city.",
    "region": f"Use no more than {SHORT_NAME_MAX_LENGTH} characters for your state or region.",
}
UNUSABLE = {
    "full_name": "Enter your name in letters, as you would write it on an application.",
    "city": "Enter the name of your city in letters.",
    "region": "Enter the name of your state or region in letters.",
}
UNREADABLE_PHONE = "Enter a phone number that can be called, or start with + and the country code."
WRONG_INTERNATIONAL_PHONE = (
    "This is not a valid phone number. Check the country code after + and the digits that follow."
)

# The domain models name some of these differently from the form.
_FORM_FIELDS = {"name": "full_name", "number": "phone"}


def check_basics(form: BasicsForm) -> Basics | RefusedForm:
    errors: dict[str, tuple[str, ...]] = {}
    full_name = _checked(form, errors, lambda: FullName(name=form.full_name))
    residence = _checked(
        form,
        errors,
        lambda: Residence(city=form.city, region=form.region.strip() or None, country=form.country),
    )
    phone = _checked(form, errors, lambda: Phone.in_country(form.phone, form.phone_code))
    markets = _checked(form, errors, lambda: Markets.model_validate({"markets": form.markets}))
    if _lacks_a_phone_code(form):
        errors["phone_code"] = (CHOOSE_PHONE_CODE,)
    if not errors and full_name and residence and phone and markets:
        return Basics(full_name=full_name, residence=residence, phone=phone, markets=markets)
    in_screen_order = [name for name in BasicsForm.model_fields if name in errors]
    return RefusedForm({name: errors[name] for name in in_screen_order})


def filled_form(facts: Sequence[ConfirmedFact]) -> BasicsForm:
    saved: dict[str, str | tuple[str, ...]] = {}
    for fact in facts:
        match fact.value:
            case FullName(name=name):
                saved["full_name"] = name
            case Residence(city=city, region=region, country=country):
                saved |= {"city": city, "region": region or "", "country": country}
            case Phone(number=number):
                saved |= _phone_fields(number)
            case Markets(markets=markets):
                saved["markets"] = tuple(markets)
    return BasicsForm.model_validate(saved)


def _lacks_a_phone_code(form: BasicsForm) -> bool:
    return "+" not in form.phone and form.phone_code not in dialing_codes()


def _phone_fields(number: str) -> dict[str, str]:
    parsed = phonenumbers.parse(number)
    region = phonenumbers.region_code_for_number(parsed)
    # Some numbers belong to no country, so only the whole of them says where they lead.
    if region is None or region not in dialing_codes():
        international = phonenumbers.PhoneNumberFormat.INTERNATIONAL
        return {"phone": phonenumbers.format_number(parsed, international)}
    national = phonenumbers.PhoneNumberFormat.NATIONAL
    return {"phone_code": region, "phone": phonenumbers.format_number(parsed, national)}


def _checked[ValueT](
    form: BasicsForm, errors: dict[str, tuple[str, ...]], build: Callable[[], ValueT]
) -> ValueT | None:
    try:
        return build()
    except ValidationError as refused:
        for error in refused.errors():
            location = str(error["loc"][0])
            field = _FORM_FIELDS.get(location, location)
            message = _message(form, field, error["type"])
            if message:
                errors[field] = (message,)
        return None


def _message(form: BasicsForm, field: str, error_type: str) -> str | None:
    if field == "markets":
        return CHOOSE_MARKET
    if field == "country":
        return CHOOSE_COUNTRY
    typed = {
        "full_name": form.full_name,
        "city": form.city,
        "region": form.region,
        "phone": form.phone,
    }[field]
    if not typed.strip():
        return MISSING[field]
    if field == "phone":
        return _phone_message(form, error_type)
    return TOO_LONG[field] if error_type in TOO_LONG_TYPES else UNUSABLE[field]


def _phone_message(form: BasicsForm, error_type: str) -> str | None:
    understood = error_type in ("phone_unreadable", "phone_invalid")
    if "+" in form.phone:
        return WRONG_INTERNATIONAL_PHONE if understood else UNREADABLE_PHONE
    label = dialing_codes().get(form.phone_code)
    if label is None:
        # Without a code a national number cannot be judged, and the code field says so.
        return None if understood else UNREADABLE_PHONE
    example = _example_number(form.phone_code)
    if error_type == "phone_invalid":
        return (
            f"This is not a valid number with the code {label}, where one looks like {example}. "
            "Check both, or start with + and the country code."
        )
    return (
        f"Enter a phone number that can be called, such as {example}, "
        "or start with + and the country code."
    )


def _example_number(region: str) -> str:
    mobile = phonenumbers.PhoneNumberType.MOBILE
    example = phonenumbers.example_number_for_type(region, mobile)
    if example is None:
        raise LookupError(f"there is no example phone number for {region}")
    return phonenumbers.format_number(example, phonenumbers.PhoneNumberFormat.NATIONAL)
