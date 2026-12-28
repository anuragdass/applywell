import pytest

from applywell.schemas.hunter import HunterCompany
from applywell.services.listed_contacts import choose_listed_contact, company_words

PAGE = "https://orchard.example/team"
RECRUITER: dict[str, object] = {
    "value": "meera@orchard.example",
    "type": "personal",
    "provenance": "found",
    "confidence": 94,
    "first_name": "Meera",
    "position": "Talent Partner",
    "verification": {"status": "valid"},
    "sources": [
        {"uri": "https://old.example", "still_on_page": False},
        {"uri": PAGE, "still_on_page": True},
    ],
}
TEAM = RECRUITER | {
    "value": "careers@orchard.example",
    "type": "generic",
    "confidence": 80,
    "first_name": None,
    "position": None,
}


def listed(*emails: dict[str, object], **company: object) -> HunterCompany:
    said: dict[str, object] = {"organization": "Example Orchard", "emails": list(emails)}
    return HunterCompany.model_validate(said | company)


def test_the_address_of_the_team_comes_before_one_person() -> None:
    contact = choose_listed_contact("Example Orchard", listed(RECRUITER, TEAM))

    assert contact
    assert (contact.address, contact.source) == ("careers@orchard.example", "lookup")
    assert (contact.first_name, contact.page) == (None, PAGE)


def test_a_person_who_hires_is_shown_with_what_they_do_and_where_it_stands() -> None:
    contact = choose_listed_contact("Example Orchard, Inc.", listed(RECRUITER))

    assert contact
    assert (contact.first_name, contact.shown, contact.page) == ("Meera", "Talent Partner", PAGE)


@pytest.mark.parametrize(
    "changed",
    [
        {"position": "Payroll Manager"},
        {"position": None},
        {"confidence": 40},
        {"confidence": None},
        {"provenance": "inferred"},
        {"verification": {"status": "invalid"}},
        {"sources": []},
        {"sources": [{"uri": PAGE, "still_on_page": False}]},
        {"sources": [{"uri": "javascript:alert(1)", "still_on_page": True}]},
        {"value": "not an address"},
    ],
)
def test_whoever_is_not_certain_to_hire_is_not_written_to(changed: dict[str, object]) -> None:
    assert choose_listed_contact("Example Orchard", listed(RECRUITER | changed)) is None


def test_a_general_address_of_the_employer_is_not_for_applicants() -> None:
    assert (
        choose_listed_contact("Example Orchard", listed(TEAM | {"value": "info@o.example"})) is None
    )


@pytest.mark.parametrize(
    "company",
    [
        {"organization": "Example Orchard Bank"},
        {"organization": None},
        {"webmail": True},
        {"disposable": True},
    ],
)
def test_another_company_of_a_like_name_is_not_taken_for_the_employer(
    company: dict[str, object],
) -> None:
    assert choose_listed_contact("Example Orchard", listed(RECRUITER, **company)) is None


def test_the_form_of_a_company_does_not_tell_it_apart() -> None:
    assert company_words("Example Orchard Pvt. Ltd.") == company_words("example orchard")
    assert company_words("Limited") == ("limited",)
