import tomllib
from typing import get_args
from urllib.parse import quote

import pytest
from pydantic import ValidationError

from applywell.db.connection import Database
from applywell.schemas.job_boards import JobBoardAddress
from applywell.schemas.jobs import Platform
from applywell.schemas.starter_companies import Market, StarterCompany, company_name_key
from applywell.services.job_board_links import job_board_address
from applywell.services.starter_companies import parse_starter_companies, starter_companies
from tests.job_boards import add_job_board

BOARD_PAGES: dict[tuple[Platform, str | None], str] = {
    ("greenhouse", None): "https://job-boards.greenhouse.io/",
    ("ashby", None): "https://jobs.ashbyhq.com/",
    ("lever", "global"): "https://jobs.lever.co/",
    ("lever", "eu"): "https://jobs.eu.lever.co/",
}


def public_link(address: JobBoardAddress) -> str:
    if address.platform == "workday":
        tenant, _, site = address.name.partition("/")
        return f"https://{tenant}.{address.region}.myworkdayjobs.com/{site}"
    return BOARD_PAGES[address.platform, address.region] + quote(address.name)


def entry(
    company: str = "Example Orchard",
    *,
    platform: str = "greenhouse",
    name: str = "example-orchard",
    region: str | None = None,
    markets: str | None = '["us"]',
) -> str:
    region_key = f', region = "{region}"' if region else ""
    lines = [
        "[[companies]]",
        f'company = "{company}"',
        f'address = {{ platform = "{platform}", name = "{name}"{region_key} }}',
        f"markets = {markets}" if markets else "",
    ]
    return "\n".join(lines)


def listed(*entries: str) -> str:
    return "\n".join(entries)


def test_every_entry_is_typed() -> None:
    text = listed(
        entry(markets='["india", "us"]', name="Example-Orchard"),
        entry(
            "Example Grove",
            platform="lever",
            name="Example-Grove",
            region="eu",
            markets='["india"]',
        ),
    )

    assert parse_starter_companies(text) == (
        StarterCompany(
            company="Example Orchard",
            address=JobBoardAddress(platform="greenhouse", name="example-orchard"),
            markets=("india", "us"),
        ),
        StarterCompany(
            company="Example Grove",
            address=JobBoardAddress(platform="lever", name="Example-Grove", region="eu"),
            markets=("india",),
        ),
    )


def twice(first: str, second: str) -> str:
    return listed(entry(first, name="first"), entry(second, name="second"))


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param("Example Orchard", "EXAMPLE orchard ", id="capitals"),
        pytest.param("Caf\u00e9", "Cafe", id="accent"),
        pytest.param("Caf\u00e9", "Cafe\u0301", id="precomposed and decomposed"),
        pytest.param("Orchard.AI", "OrchardAI", id="punctuation"),
        pytest.param("Example Orchard", "Example  Orchard", id="spacing"),
        pytest.param("Example", "Example\u200b", id="zero-width space"),
    ],
)
def test_one_company_written_two_ways_is_refused(first: str, second: str) -> None:
    with pytest.raises(ValidationError, match="repeated company name") as refusal:
        parse_starter_companies(twice(first, second))

    assert f"{first!r} and {second.strip()!r}" in str(refusal.value)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param("\u0915\u092e", "\u0915\u093e\u092e", id="Devanagari vowel sign"),
        pytest.param("\u0438", "\u0439", id="Cyrillic letters"),
        pytest.param("\u682a\u5f0f", "\u682a", id="Japanese"),
        pytest.param("C++", "C", id="symbols"),
        pytest.param("!!!", "???", id="punctuation only"),
        pytest.param("\u2605", "\u2606", id="symbols only"),
    ],
)
def test_names_that_differ_are_both_kept(first: str, second: str) -> None:
    assert len(parse_starter_companies(twice(first, second))) == 2


@pytest.mark.parametrize("name", ["\u0915\u092e", "\u682a", "!!!", "\u2605", "\u200b"])
def test_no_name_has_an_empty_key(name: str) -> None:
    assert company_name_key(name)


def test_an_accented_name_sorts_with_its_plain_letter() -> None:
    assert company_name_key("\u00c9clair") < company_name_key("Zoox")


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        pytest.param(
            listed(entry(), entry("Example Grove", name="Example-Orchard")),
            "repeated job board, shared by 'Example Orchard' and 'Example Grove'",
            id="same board in other capitals",
        ),
        pytest.param(entry(markets=None), "markets: Field required", id="no market key"),
        pytest.param(entry(markets="[]"), "at least 1 item", id="empty markets"),
        pytest.param(entry(markets='["us", "us"]'), "market is repeated", id="market twice"),
        pytest.param(entry(markets='["france"]'), "'us' or 'india'", id="unknown market"),
        pytest.param(entry() + '\nwebsite = "a"', "website: Extra inputs", id="unknown field"),
        pytest.param(entry() + "\n[settings]", "Extra inputs", id="unknown table"),
        pytest.param(entry("  "), "at least 1 character", id="blank company name"),
        pytest.param(entry(platform="orchard"), "address.platform", id="unknown platform"),
        pytest.param(entry(platform="lever"), "region", id="Lever without a region"),
        pytest.param(entry(platform="workday"), "region", id="Workday without a region"),
        pytest.param(entry(region="eu"), "region", id="region outside Lever"),
        pytest.param("", "companies", id="empty file"),
        pytest.param("companies = []", "at least 1 item", id="empty list"),
        pytest.param("companies = [1]", "valid dictionary", id="entry that is not a table"),
    ],
)
def test_a_faulty_list_is_refused(text: str, problem: str) -> None:
    with pytest.raises(ValidationError, match=problem):
        parse_starter_companies(text)


def test_a_faulty_entry_is_named() -> None:
    text = listed(entry("One", name="one"), entry("Two", name="two"), entry("Three", markets="[]"))

    with pytest.raises(ValidationError, match="company 'Three': markets"):
        parse_starter_companies(text)


def test_a_file_that_is_not_toml_is_refused() -> None:
    with pytest.raises(tomllib.TOMLDecodeError):
        parse_starter_companies("[[companies]\n")


def test_one_board_name_can_be_used_on_every_platform_and_region() -> None:
    text = listed(
        entry("One", name="orchard"),
        entry("Two", platform="ashby", name="orchard"),
        entry("Three", platform="lever", name="orchard", region="global"),
        entry("Four", platform="lever", name="Orchard", region="global"),
        entry("Five", platform="lever", name="orchard", region="eu"),
    )

    assert len(parse_starter_companies(text)) == 5


def test_the_shipped_list_is_valid_and_read_once() -> None:
    assert starter_companies() is starter_companies()


def test_the_shipped_list_is_sorted_by_company_name() -> None:
    keys = [company_name_key(entry.company) for entry in starter_companies()]

    assert keys == sorted(keys)


def test_the_shipped_list_covers_both_markets_and_every_platform() -> None:
    companies = starter_companies()

    assert len(companies) >= 150
    assert {entry.address.platform for entry in companies} == set(get_args(Platform.__value__))
    assert {market for entry in companies for market in entry.markets} == set(
        get_args(Market.__value__)
    )
    assert sum("india" in entry.markets for entry in companies) >= 50


@pytest.mark.parametrize("company", starter_companies(), ids=lambda company: company.company)
def test_each_shipped_board_is_the_one_its_public_link_names(company: StarterCompany) -> None:
    assert job_board_address(public_link(company.address)) == company.address


async def test_every_shipped_address_can_be_stored(database: Database) -> None:
    async with database.unit_of_work() as session:
        stored = [await add_job_board(session, entry.address) for entry in starter_companies()]

    assert [(board.platform, board.name, board.region) for board in stored] == [
        (entry.address.platform, entry.address.name, entry.address.region)
        for entry in starter_companies()
    ]
