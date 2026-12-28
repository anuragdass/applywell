"""The page where an application to a Greenhouse job is filled in, as a person would fill it in."""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from importlib.resources import files
from typing import Final, Literal
from urllib.parse import parse_qsl, urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import FilePayload, Locator, Page, Response, Route
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from applywell.clients.submission_gate import SubmissionGate
from applywell.schemas.form_entries import (
    ChoiceEntry,
    EntryObstacle,
    EntryProblem,
    FileEntry,
    FormEntry,
    JobRow,
    JobsEntry,
    PageField,
    PhoneEntry,
    PlaceEntry,
    StudiesEntry,
    StudyRow,
    TextEntry,
    TextForFileEntry,
    TickEntry,
)
from applywell.schemas.resume_facts import PartialDate
from applywell.schemas.submission_states import SendingOutcome, Stop, StopReason

_ADDRESS: Final = "https://job-boards.greenhouse.io/embed/job_app?for={board}&token={job_id}"
_READ_FIELDS: Final = files("applywell.clients").joinpath("greenhouse_page.js").read_text("utf-8")
_FIELDS: TypeAdapter[tuple[PageField, ...]] = TypeAdapter(tuple[PageField, ...])
# What is typed before React has taken over the page is lost.
_TAKES_INPUT: Final = """() => {
  const form = document.getElementById("application-form");
  return form && Object.keys(form).some((key) => key.startsWith("__reactProps"));
}"""
_COUNTRY_CODE: Final = "country"
_PLACE: Final = "candidate-location"
_PARTS_OF_QUESTIONS: Final = (
    (re.compile(rf"{_COUNTRY_CODE}"), "phone"),
    (re.compile(rf"{_PLACE}"), "location"),
    (re.compile(r"(school|degree|discipline|(start|end)-(month|year))--\d+"), "educations"),
    (
        re.compile(r"(company-name|title|(start|end)-date-(month|year)|current-role)-\d+"),
        "employments",
    ),
)
# With its plus sign.
_LONGEST_COUNTRY_CODE: Final = 4
_MONTHS: Final = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


# What the page is told when an application was not taken.
_REFUSALS: Final[Mapping[str, StopReason]] = {
    "captcha-failed": "captcha",
    "captcha-retry": "captcha",
    "invalid-attributes": "answers_refused",
    "invalid-attachment": "file_refused",
}
_CLIENT_ERRORS: Final = range(400, 500)


class FormNotThereError(Exception):
    pass


class _Refusal(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    code: str
    message: str = ""
    security_code_recipient: str | None = None


class _ObstacleError(Exception):
    def __init__(self, obstacle: EntryObstacle, offered: Sequence[str] = ()) -> None:
        super().__init__(obstacle)
        self.obstacle = obstacle
        self.offered = tuple(offered)


class GreenhousePage:
    def __init__(self, page: Page, *, step_seconds: float, load_seconds: float) -> None:
        self._page = page
        self._gate = SubmissionGate(page)
        self._load_seconds = load_seconds
        self._load_milliseconds = load_seconds * 1000
        page.set_default_timeout(step_seconds * 1000)

    async def open(self, board: str, job_id: str) -> None:
        await self._gate.close()
        await self._page.goto(
            _ADDRESS.format(board=board, job_id=job_id), timeout=self._load_milliseconds
        )
        if not await self._page.locator("#application-form").count():
            raise FormNotThereError("the page shows no form to apply with")
        await self._page.wait_for_function(_TAKES_INPUT, timeout=self._load_milliseconds)

    async def fill(self, entries: Sequence[FormEntry]) -> tuple[EntryProblem, ...]:
        """Enters everything, and reports what the page did not take or asks for besides."""
        problems = [problem for entry in entries if (problem := await self._enter(entry))]
        reported = {problem.question_id for problem in problems}
        for field in await self.fields():
            question_id = _question_of(field.id)
            if field.required and not field.filled and question_id not in reported:
                problems.append(
                    EntryProblem(question_id=question_id, obstacle="unanswered", asked=field.label)
                )
        return tuple(problems)

    async def send(self, begin: Callable[[], Awaitable[bool]]) -> SendingOutcome | Stop | None:
        """Presses the button once. What was entered leaves the browser only after `begin` has said
        yes, and None means that it said no."""
        button = self._page.locator("#application-form [type=submit]")
        async with self._gate.expecting() as application:
            try:
                await button.click(no_wait_after=True)
            except PlaywrightTimeoutError:
                if await button.is_disabled():
                    return Stop(reason="captcha")
                raise
            await self._wait_for_a_reaction(application)
            if not application.done():
                return await self._why_nothing_left()
            route = application.result()
            if not await begin():
                await route.abort()
                return None
            return await self._outcome_of(route)

    async def follow_the_person(
        self,
        begin: Callable[[], Awaitable[bool]],
        reopen: Callable[[], Awaitable[bool]],
        left: asyncio.Event,
    ) -> SendingOutcome | Stop | None:
        """The person presses the button, again after each refusal, until it is sent or they have
        left. What has gone through the gate by then is waited for. None means that nothing was."""
        refusal: Stop | None = None
        while True:
            # Listens before anything else, as the page may try again by itself.
            async with self._gate.expecting() as application:
                if refusal and not await reopen():
                    return refusal
                if not await _came_before(application, left):
                    return None
                route = application.result()
                if not await begin():
                    await route.abort()
                    return None
                outcome = await self._outcome_of(route)
            if not isinstance(outcome, Stop):
                return outcome
            refusal = outcome

    async def _wait_for_a_reaction(self, application: asyncio.Future[Route]) -> None:
        marked = self._page.locator("#application-form [aria-invalid=true]").first
        refused = asyncio.ensure_future(marked.wait_for(timeout=0))
        reactions: set[asyncio.Future[Route] | asyncio.Future[None]] = {application, refused}
        try:
            await asyncio.wait(
                reactions,
                timeout=self._load_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            refused.cancel()
            await asyncio.gather(refused, return_exceptions=True)

    async def _why_nothing_left(self) -> Stop:
        problems = tuple(
            EntryProblem(
                question_id=_question_of(field.id),
                obstacle="not_taken" if field.filled else "unanswered",
                asked=field.label,
            )
            for field in await self.fields()
            if field.refused
        )
        return Stop(reason="page_differs" if problems else "page_failed", problems=problems)

    async def _outcome_of(self, route: Route) -> SendingOutcome | Stop:
        try:
            await route.fallback()
            async with asyncio.timeout(self._load_seconds):
                response = await route.request.response()
                if response is None:
                    return "unconfirmed"
                return "sent" if response.ok else await self._refusal(response)
        except PlaywrightError, TimeoutError:
            return "unconfirmed"

    async def _refusal(self, response: Response) -> SendingOutcome | Stop:
        try:
            refusal = _Refusal.model_validate_json(await response.body())
        except ValidationError:
            # A server that failed may have kept the application all the same.
            return Stop(reason="refused") if response.status in _CLIENT_ERRORS else "unconfirmed"
        if refusal.security_code_recipient is not None:
            return Stop(reason="security_code")
        reason = _REFUSALS.get(refusal.code, "refused")
        if reason != "answers_refused":
            return Stop(reason=reason)
        named = {name.strip() for name in refusal.message.split(",")}
        problems = tuple(
            EntryProblem(
                question_id=_question_of(field.id), obstacle="not_taken", asked=field.label
            )
            for field in await self.fields()
            if field.id in named
        )
        return Stop(reason=reason, problems=problems)

    async def fields(self) -> tuple[PageField, ...]:
        return _FIELDS.validate_python(await self._page.evaluate(_READ_FIELDS))

    async def _enter(self, entry: FormEntry) -> EntryProblem | None:
        try:
            await self._make(entry)
        except _ObstacleError as error:
            return EntryProblem(
                question_id=entry.question_id, obstacle=error.obstacle, offered=error.offered
            )
        except PlaywrightTimeoutError:
            return EntryProblem(question_id=entry.question_id, obstacle="not_taken")
        return None

    async def _make(self, entry: FormEntry) -> None:
        match entry:
            case TextEntry():
                await self._write(entry.question_id, entry.text)
            case TextForFileEntry():
                await self._write_instead_of_file(entry)
            case PhoneEntry():
                await self._write_phone(entry)
            case PlaceEntry():
                await self._choose_place(entry.place)
            case ChoiceEntry():
                await self._choose_all(entry)
            case TickEntry():
                await self._tick(self._boxes(entry.question_id))
            case FileEntry():
                await self._attach(entry)
            case JobsEntry():
                await self._write_jobs(entry.rows)
            case StudiesEntry():
                await self._write_studies(entry.rows)

    async def _write(self, field_id: str, text: str) -> None:
        field = await self._present(field_id)
        longest = await field.get_attribute("maxlength")
        if longest and _length_in_a_page(text) > int(longest):
            raise _ObstacleError("too_long")
        await field.fill(text)
        if await field.input_value() != text:
            raise _ObstacleError("not_taken")

    async def _write_instead_of_file(self, entry: TextForFileEntry) -> None:
        opens = self._page.get_by_test_id(f"{entry.question_id}-text")
        if not await opens.count():
            raise _ObstacleError("not_on_page")
        await opens.click()
        field_id = f"{entry.question_id}_text"
        await self._field(field_id).wait_for()
        await self._write(field_id, entry.text)

    async def _write_phone(self, entry: PhoneEntry) -> None:
        phone = await self._present(entry.question_id)
        await phone.fill(entry.number)
        if _without_spaces(await phone.input_value()) != entry.number:
            raise _ObstacleError("not_taken")
        country = self._field(_COUNTRY_CODE)
        if not await country.count():
            return
        # The page takes the country from the number itself.
        codes = "|".join(
            re.escape(entry.number[:length]) for length in range(2, _LONGEST_COUNTRY_CODE + 1)
        )
        own_code = re.compile(rf"^\s*({codes})\s*$")
        await self._chosen(country).filter(has_text=own_code).wait_for()

    async def _choose_place(self, place: str) -> None:
        box = await self._present(_PLACE)
        # Only the name of a city finds anything.
        await self._search(box, place.split(",", maxsplit=1)[0].strip())
        options = self._options(_PLACE)
        offered = await self._texts(options)
        fitting = {name for name in offered if _is_the_place(name, place)}
        if len(fitting) != 1:
            raise await self._not_offered(box, offered)
        await self._pick(box, options, fitting.pop())

    async def _choose_all(self, entry: ChoiceEntry) -> None:
        boxes = self._boxes(entry.question_id)
        if await boxes.count():
            for choice in entry.choices:
                await self._tick(boxes.and_(self._page.locator(f"[value={_quoted(choice.id)}]")))
            return
        box = await self._present(entry.question_id)
        for choice in entry.choices:
            await self._choose(entry.question_id, choice.label)
        if await self._chosen(box).count() != len(entry.choices):
            raise _ObstacleError("not_taken")
        if entry.free_text is not None:
            await self._write(f"{entry.question_id}-freeform", entry.free_text)

    async def _choose(self, field_id: str, label: str) -> None:
        box = await self._present(field_id)
        await self._show_list(box)
        options = self._options(field_id)
        await options.first.wait_for()
        await self._pick(box, options, label)

    async def _choose_searched(self, field_id: str, names: Sequence[str]) -> None:
        """The first of the names that the list has. Without any, the field stays empty."""
        box = self._field(field_id)
        if not await box.count():
            return
        for name in names:
            await self._search(box, name)
            options = self._options(field_id)
            offered = [text.casefold() for text in await self._texts(options)]
            if (wanted := _plain(name).casefold()) in offered:
                await options.nth(offered.index(wanted)).click()
                return
        await box.press("Escape")

    async def _show_list(self, box: Locator) -> None:
        # A click on an open list closes it.
        if await box.get_attribute("aria-expanded") != "true":
            await box.click()

    async def _search(self, box: Locator, text: str) -> None:
        await self._show_list(box)
        # Before the answer comes, the page can say for a moment that nothing was found.
        async with self._page.expect_response(lambda response: _asks_for(response.url, text)):
            await box.fill(text)
        shell = self._page.locator(".select-shell").filter(has=box)
        await shell.locator(".select__menu-notice--loading").wait_for(state="hidden")

    async def _pick(self, box: Locator, options: Locator, label: str) -> None:
        offered = await self._texts(options)
        wanted = _plain(label)
        if wanted not in offered:
            raise await self._not_offered(box, offered)
        await options.nth(offered.index(wanted)).click()
        if wanted not in await self._texts(self._chosen(box)):
            raise _ObstacleError("not_taken")

    async def _not_offered(self, box: Locator, offered: Sequence[str]) -> _ObstacleError:
        await box.press("Escape")
        return _ObstacleError("not_offered", offered)

    async def _tick(self, box: Locator) -> None:
        if await box.count() != 1:
            raise _ObstacleError("not_on_page")
        await box.check()

    async def _attach(self, entry: FileEntry) -> None:
        field = await self._present(entry.question_id)
        await field.set_input_files(
            FilePayload(name=entry.name, mimeType=entry.media_type, buffer=entry.content)
        )
        # The page sends the file away at once, and shows its name when that has worked.
        upload = self._page.locator(
            f"[aria-labelledby={_quoted(f'upload-label-{entry.question_id}')}]"
        )
        await upload.locator(".file-upload__filename").wait_for(timeout=self._load_milliseconds)

    async def _write_jobs(self, rows: Sequence[JobRow]) -> None:
        await self._present("company-name-0")
        for number, row in enumerate(rows):
            await self._add_row(number, ".employment--container")
            await self._write_if_asked(f"company-name-{number}", row.employer)
            await self._write_if_asked(f"title-{number}", row.title)
            await self._date_if_asked(
                f"start-date-month-{number}", f"start-date-year-{number}", row.start
            )
            if row.current:
                await self._tick(self._boxes(f"current-role-{number}"))
            else:
                await self._date_if_asked(
                    f"end-date-month-{number}", f"end-date-year-{number}", row.end
                )

    async def _write_studies(self, rows: Sequence[StudyRow]) -> None:
        container = self._page.locator(".education--container")
        if not await container.count():
            raise _ObstacleError("not_on_page")
        for number, row in enumerate(rows):
            await self._add_row(number, ".education--container")
            await self._choose_searched(f"school--{number}", row.schools)
            await self._choose_searched(f"degree--{number}", row.degrees)
            await self._choose_searched(f"discipline--{number}", row.disciplines)
            await self._date_if_asked(f"start-month--{number}", f"start-year--{number}", row.start)
            await self._date_if_asked(f"end-month--{number}", f"end-year--{number}", row.end)

    async def _add_row(self, number: int, container: str) -> None:
        if number:
            await self._page.locator(container).locator(".add-another-button").click()

    async def _write_if_asked(self, field_id: str, text: str | None) -> None:
        if text is not None and await self._field(field_id).count():
            await self._write(field_id, text)

    async def _date_if_asked(self, month_id: str, year_id: str, date: PartialDate | None) -> None:
        if date is None:
            return
        if date.month is not None and await self._field(month_id).count():
            await self._choose(month_id, _MONTHS[date.month - 1])
        await self._write_if_asked(year_id, str(date.year))

    async def _present(self, field_id: str) -> Locator:
        field = self._field(field_id)
        if not await field.count():
            raise _ObstacleError("not_on_page")
        return field

    def _field(self, field_id: str) -> Locator:
        return self._page.locator(f"[id={_quoted(field_id)}]")

    def _boxes(self, name: str) -> Locator:
        return self._page.locator(f"input[name={_quoted(name)}]")

    def _options(self, field_id: str) -> Locator:
        listed = f"react-select-{field_id}-listbox"
        return self._page.locator(f"[id={_quoted(listed)}] [role=option]")

    async def _texts(self, found: Locator) -> list[str]:
        return [_plain(text) for text in await found.all_inner_texts()]

    def _chosen(self, box: Locator) -> Locator:
        control = self._page.locator(".select__control").filter(has=box)
        return control.locator(".select__single-value, .select__multi-value__label")


async def _came_before(application: asyncio.Future[Route], left: asyncio.Event) -> bool:
    leaving = asyncio.ensure_future(left.wait())
    reactions: set[asyncio.Future[Route] | asyncio.Future[Literal[True]]] = {
        application,
        leaving,
    }
    try:
        await asyncio.wait(reactions, return_when=asyncio.FIRST_COMPLETED)
    finally:
        leaving.cancel()
    return application.done()


def _question_of(field_id: str) -> str:
    named = (question for part, question in _PARTS_OF_QUESTIONS if part.fullmatch(field_id))
    return next(named, field_id.removesuffix("-freeform"))


def _asks_for(address: str, text: str) -> bool:
    return any(value == text for _, value in parse_qsl(urlsplit(address).query))


def _quoted(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _plain(text: str) -> str:
    return " ".join(text.split())


def _without_spaces(text: str) -> str:
    return "".join(text.split())


def _parts(place: str) -> list[str]:
    return [part.strip().casefold() for part in place.split(",")]


def _is_the_place(name: str, place: str) -> bool:
    """Whether the name has the same city and, in their order, the other parts of the place."""
    offered, wanted = _parts(name), _parts(place)
    remaining: Iterator[str] = iter(offered[1:])
    return offered[0] == wanted[0] and all(part in remaining for part in wanted[1:])


def _length_in_a_page(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2
