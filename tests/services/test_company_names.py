import pytest

from applywell.services.company_names import company_words, without_legal_form


@pytest.mark.parametrize(
    "name",
    [
        "Example Orchard",
        "Example Orchard, Inc.",
        "Example Orchard Pvt. Ltd.",
        "Example Orchard (P) Ltd",
        "Example Orchard, L.L.C.",
        "Example Orchard PLLC",
        "Example Orchard (OPC) Private Limited",
        "Example Orchard & Co.",
        "Example Orchard and Company",
    ],
)
def test_the_legal_form_is_no_part_of_the_name(name: str) -> None:
    assert company_words(name) == ("example", "orchard")


@pytest.mark.parametrize("name", ["Limited", "Company Bakery", "Incline", "Group P", "Costco"])
def test_a_name_that_only_looks_like_one_stays(name: str) -> None:
    assert without_legal_form(name) == name
