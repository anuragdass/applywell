from applywell.services.countries import country_names, dialing_codes


def test_the_united_states_and_india_come_first_and_the_rest_by_the_name_shown() -> None:
    names = country_names()

    assert list(names)[:2] == ["US", "IN"]
    listed = list(names.values())[2:]
    assert listed[0] == "Afghanistan"
    assert listed.index("Åland Islands") < listed.index("Belgium")
    assert listed.index("British Virgin Islands") < listed.index("Brunei") < listed.index("Chad")
    assert len(set(names)) == len(names) > 240


def test_countries_are_named_as_people_say_them() -> None:
    names = country_names()

    assert [names[code] for code in ("IR", "TW", "VI", "CD", "RU", "VA")] == [
        "Iran",
        "Taiwan",
        "U.S. Virgin Islands",
        "Democratic Republic of the Congo",
        "Russia",
        "Vatican City",
    ]
    inverted = [name for name in names.values() if ", The " in name or name.endswith(" of")]
    assert inverted == []


def test_each_country_with_telephones_is_offered_with_its_code() -> None:
    codes = dialing_codes()

    assert list(codes.values())[:2] == ["United States (+1)", "India (+91)"]
    assert "AQ" not in codes
    assert codes.keys() <= country_names().keys()
