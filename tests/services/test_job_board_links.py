import pytest

from applywell.clients.job_feed import BoardNameInvalidError
from applywell.schemas.job_boards import JobBoardAddress
from applywell.schemas.jobs import Platform
from applywell.schemas.lever import LeverRegion
from applywell.services.job_board_links import (
    NoCompanyInLinkError,
    NotALinkError,
    UnsupportedSiteError,
    job_board_address,
)

GREENHOUSE = JobBoardAddress(platform="greenhouse", name="example-orchard")
ASHBY = JobBoardAddress(platform="ashby", name="example-orchard")
LEVER = JobBoardAddress(platform="lever", name="Example-Orchard", region="global")
LEVER_EU = JobBoardAddress(platform="lever", name="Example-Orchard", region="eu")
WORKDAY = JobBoardAddress(platform="workday", name="orchard/Orchard_Careers", region="wd12")


@pytest.mark.parametrize(
    ("link", "address"),
    [
        ("https://boards.greenhouse.io/example-orchard", GREENHOUSE),
        ("https://job-boards.greenhouse.io/example-orchard", GREENHOUSE),
        ("https://boards.eu.greenhouse.io/example-orchard", GREENHOUSE),
        ("https://job-boards.eu.greenhouse.io/example-orchard", GREENHOUSE),
        ("https://job-boards.greenhouse.io/example-orchard/jobs/1234567", GREENHOUSE),
        ("https://boards.greenhouse.io/embed/job_board?for=example-orchard", GREENHOUSE),
        ("https://boards.greenhouse.io/embed/job_board/js?for=example-orchard", GREENHOUSE),
        ("https://job-boards.greenhouse.io/embed/job_app?token=12&for=example-orchard", GREENHOUSE),
        ("https://job-boards.eu.greenhouse.io/embed/job_board?for=Example-Orchard", GREENHOUSE),
        ("https://jobs.ashbyhq.com/example-orchard", ASHBY),
        ("https://jobs.ashbyhq.com/Example-Orchard/0f1e2d3c/application", ASHBY),
        ("https://jobs.ashbyhq.com/example-orchard/embed?version=2", ASHBY),
        ("https://jobs.lever.co/Example-Orchard", LEVER),
        ("https://jobs.lever.co/Example-Orchard/0f1e2d3c/apply", LEVER),
        ("https://jobs.eu.lever.co/Example-Orchard", LEVER_EU),
        ("https://jobs.eu.lever.co/Example-Orchard/0f1e2d3c", LEVER_EU),
        ("jobs.lever.co/Example-Orchard", LEVER),
        ("http://jobs.lever.co/Example-Orchard", LEVER),
        ("www.jobs.lever.co/Example-Orchard", LEVER),
        ("https://www.jobs.lever.co/Example-Orchard/", LEVER),
        ("https://jobs.lever.co/Example-Orchard?lever-source=LinkedIn", LEVER),
        ("https://jobs.lever.co/Example-Orchard/#open-roles", LEVER),
        ("  \n\thttps://jobs.lever.co/Example-Orchard \u00a0\n", LEVER),
        ("HTTPS://Jobs.EU.Lever.CO/Example-Orchard", LEVER_EU),
        ("jobs.lever.co:443/Example-Orchard", LEVER),
        ("jobs.lever.co/Example%2DOrchard", LEVER),
        ("https://orchard.wd12.myworkdayjobs.com/Orchard_Careers", WORKDAY),
        ("https://orchard.wd12.myworkdayjobs.com/en-US/Orchard_Careers?q=garden", WORKDAY),
        ("https://Orchard.wd12.myworkdayjobs.com/de/Orchard_Careers/job/Pune/A_R1", WORKDAY),
        ("jobs.lever.co/embed", JobBoardAddress(platform="lever", name="embed", region="global")),
    ],
)
def test_a_link_to_a_board_gives_its_address(link: str, address: JobBoardAddress) -> None:
    assert job_board_address(link) == address


@pytest.mark.parametrize(
    ("platform", "region", "name"),
    [
        ("greenhouse", None, "example-orchard"),
        ("ashby", None, "example-orchard"),
        ("lever", "global", "Example-Orchard"),
        ("lever", "eu", "Example-Orchard"),
    ],
)
def test_a_name_loses_its_capitals_only_where_the_platform_ignores_them(
    platform: Platform, region: LeverRegion | None, name: str
) -> None:
    address = JobBoardAddress(platform=platform, name="Example-Orchard", region=region)

    assert address.name == name


@pytest.mark.parametrize(
    "link",
    [
        "jobs.ashbyhq.com/Example%20Orchard",
        "jobs.ashbyhq.com/Example Orchard",
        "https://jobs.ashbyhq.com/EXAMPLE%20ORCHARD/0f1e2d3c",
    ],
)
def test_an_ashby_name_can_hold_spaces(link: str) -> None:
    assert job_board_address(link) == JobBoardAddress(platform="ashby", name="example orchard")


@pytest.mark.parametrize(
    "link",
    [
        "",
        "   ",
        "example orchard",
        "orchard",
        "the jobs are at jobs.lever.co/example-orchard",
        "https://",
        "ftp://jobs.lever.co/example-orchard",
        "jobs.lever.co/example\x00orchard",
        "jobs.lever.co/example\norchard",
        "jobs.lever.co/example\u200borchard",
        "jobs.lever.co:port/example-orchard",
        "jobs.lever.co/" + "a" * 100_000,
    ],
    ids=[
        "empty",
        "blank",
        "words",
        "one word",
        "sentence",
        "scheme only",
        "other scheme",
        "nul",
        "line break",
        "invisible character",
        "bad port",
        "very long",
    ],
)
def test_text_that_is_not_a_link_is_refused(link: str) -> None:
    with pytest.raises(NotALinkError):
        job_board_address(link)


@pytest.mark.parametrize(
    "link",
    [
        "boards.greenhouse.io",
        "https://www.job-boards.greenhouse.io/",
        "boards.greenhouse.io/embed/job_board",
        "boards.greenhouse.io/embed/job_board?for=",
        "boards.greenhouse.io/embed/job_app?token=12",
        "jobs.ashbyhq.com/?utm_source=x",
        "jobs.ashbyhq.com/example-orchard/..",
        "https://jobs.lever.co/#example-orchard",
        "jobs.eu.lever.co",
        "orchard.wd12.myworkdayjobs.com",
        "orchard.wd12.myworkdayjobs.com/en-US/",
    ],
)
def test_a_job_board_link_without_a_company_is_refused(link: str) -> None:
    with pytest.raises(NoCompanyInLinkError):
        job_board_address(link)


@pytest.mark.parametrize(
    "link",
    [
        "https://example.com/careers",
        "https://example.myworkdayjobs.com/example-orchard",
        "https://www.greenhouse.io/example-orchard",
        "https://lever.co/example-orchard",
        "boards-api.greenhouse.io/v1/boards/example-orchard",
        "boards.greenhouse.io.example.com/example-orchard",
        "jobs.lever.co.example.com/example-orchard",
        "example-jobs.lever.co/example-orchard",
        "greenhouse.io@example.com",
        "https://jobs.lever.co@example.com/example-orchard",
        "https://example.com/?next=https://jobs.lever.co/example-orchard",
        "https://user@jobs.lever.co/example-orchard",
        "https://user:password@jobs.lever.co/example-orchard",
        "https://jobs.lever.co:8443/example-orchard",
        "http://jobs.lever.co:443/example-orchard",
        "https://jobs.l\u0435ver.co/example-orchard",
        "https://b\u00fccher.example/example-orchard",
        "http://127.0.0.1/example-orchard",
        "http://169.254.169.254/latest",
        "https://wd12.myworkdayjobs.com/Orchard_Careers",
        "https://orchard.other.myworkdayjobs.com/Orchard_Careers",
        "https://orchard.wd12.myworkdayjobs.com.example.com/Orchard_Careers",
    ],
)
def test_a_link_to_any_other_site_is_refused(link: str) -> None:
    with pytest.raises(UnsupportedSiteError):
        job_board_address(link)


@pytest.mark.parametrize(
    "link",
    [
        "boards.greenhouse.io/example.orchard",
        "boards.greenhouse.io/example%20orchard",
        "boards.greenhouse.io/embed/job_board?for=example%2Forchard",
        "jobs.ashbyhq.com/example%2Forchard",
        "jobs.ashbyhq.com/example%3Fx",
        "jobs.ashbyhq.com/example%20",
        "jobs.ashbyhq.com/example%00",
        "jobs.lever.co/example%20orchard",
        "jobs.lever.co/%ff",
        "jobs.lever.co/" + "a" * 101,
    ],
)
def test_a_name_the_platform_cannot_have_is_refused(link: str) -> None:
    with pytest.raises(BoardNameInvalidError):
        job_board_address(link)


@pytest.mark.parametrize(
    ("link", "error"),
    [
        ("https://user:hunter2@exa mple.com", NotALinkError),
        ("boards.greenhouse.io/hunter2@example.com", BoardNameInvalidError),
        ("jobs.ashbyhq.com/hunter2@example.com", BoardNameInvalidError),
        ("jobs.lever.co/hunter2@example.com", BoardNameInvalidError),
    ],
)
def test_a_refusal_never_repeats_the_link(link: str, error: type[Exception]) -> None:
    with pytest.raises(error) as raised:
        job_board_address(link)

    assert "hunter2" not in str(raised.value)
    assert "hunter2" not in str(raised.value.__cause__)
