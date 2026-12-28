import pytest

from applywell.services.quoting.word_proof import adds_a_number_or_name


@pytest.mark.parametrize(
    ("text", "source"),
    [
        ("Built tools in C#", "Built tools in C++"),
        ("Built tools in C++", "Built tools in C"),
        ("Cut costs by 30%", "Cut costs by 3%"),
        ("Worked with SAP", "Worked with software"),
    ],
)
def test_a_name_or_number_of_its_own_is_found(text: str, source: str) -> None:
    assert adds_a_number_or_name(text, source)


@pytest.mark.parametrize(
    ("text", "source"),
    [
        ("Tools built in C++", "Built C++ tools"),
        ("Cut costs by 30%", "Costs cut by 30 %"),
        ("Led Example's team", "led the team of example's"),
    ],
)
def test_the_same_names_and_numbers_in_other_words_add_nothing(text: str, source: str) -> None:
    assert not adds_a_number_or_name(text, source)
