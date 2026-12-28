"""The page where an application to a Lever job is filled in, as a person would fill it in."""

from collections.abc import Sequence
from importlib.resources import files
from typing import Final
from urllib.parse import urljoin, urlsplit

from playwright.async_api import FilePayload, Locator, Request, Response

from applywell.clients.application_page import (
    CLIENT_ERRORS,
    ApplicationPage,
    ObstacleError,
    asks_for,
    plain,
    quoted,
    the_place_among,
    without_spaces,
)
from applywell.clients.lever import application_address
from applywell.clients.submission_gate import SiteTraffic
from applywell.schemas.form_entries import (
    ChoiceEntry,
    DateEntry,
    EntryProblem,
    FileEntry,
    FormEntry,
    JobsEntry,
    PhoneEntry,
    PlaceEntry,
    StudiesEntry,
    TextEntry,
    TextForFileEntry,
    TickEntry,
)
from applywell.schemas.job_boards import JobBoardAddress
from applywell.schemas.submission_states import SendingOutcome, Stop

_READ_FIELDS: Final = files("applywell.clients").joinpath("lever_page.js").read_text("utf-8")
_QUESTIONS: Final = ".application-question, .section:has(> .application-additional)"
_BOXES: Final = "input[type=radio], input[type=checkbox]"
_WORDS_OF_BOXES: Final = "(boxes) => boxes.map((box) => box.closest('label')?.textContent ?? '')"
_RESUME_WAS_READ: Final = (
    ":is(.resume-upload-success, .resume-upload-failure) .resume-upload-label, "
    ".resume-upload-oversize .error-message"
)
_FILLED_IN_FROM_THE_RESUME: Final = (
    "input:is([type=text], [type=email], [type=tel], [type=url]), "
    "[name=selectedLocation], [name^='residentialLocation[']"
)
_EMPTY: Final = "(fields) => fields.forEach((field) => { field.value = ''; })"
_CAPTCHA: Final = "iframe[src*='hcaptcha.com'][src*='frame=challenge']"
_ARRIVED: Final = "/thanks"


def _is_an_application(request: Request) -> bool:
    return urlsplit(request.url).path.endswith("/apply")


def _is_an_upload(request: Request) -> bool:
    return urlsplit(request.url).path == "/parseResume"


_TRAFFIC: Final = SiteTraffic(
    servers="lever.co", is_an_application=_is_an_application, is_an_upload=_is_an_upload
)


class LeverPage(ApplicationPage):
    async def fill(self, entries: Sequence[FormEntry]) -> tuple[EntryProblem, ...]:
        # The page reads the resume and fills in what it finds there, so the resume goes first.
        return await super().fill(sorted(entries, key=lambda entry: entry.kind != "file"))

    @property
    def _traffic(self) -> SiteTraffic:
        return _TRAFFIC

    @property
    def _reads_fields(self) -> str:
        return _READ_FIELDS

    @property
    def _button(self) -> Locator:
        return self._form.locator("#btn-submit")

    @property
    def _objection(self) -> Locator:
        return self._page.locator(_CAPTCHA).locator("visible=true")

    def _address(self, board: JobBoardAddress, job_id: str) -> str:
        return application_address(board, job_id)

    async def _become_ready(self) -> None:
        await self._page.wait_for_load_state("load", timeout=self._load_milliseconds)

    def _question_of(self, field_id: str) -> str:
        return field_id

    async def _why_nothing_left(self) -> Stop:
        found = await super()._why_nothing_left()
        if found.problems or not await self._objection.count():
            return found
        return Stop(reason="captcha")

    async def _verdict(self, response: Response) -> SendingOutcome | Stop:
        leads_to = await response.header_value("location") or ""
        if urlsplit(urljoin(response.url, leads_to)).path.endswith(_ARRIVED):
            return "sent"
        return Stop(reason="refused") if response.status in CLIENT_ERRORS else "unconfirmed"

    async def _make(self, entry: FormEntry) -> None:
        match entry:
            case TextEntry():
                await self._write_into(await self._present(entry.question_id), entry.text)
            case PhoneEntry():
                await self._write_phone(entry)
            case PlaceEntry():
                await self._choose_place(entry)
            case ChoiceEntry():
                await self._choose(entry)
            case TickEntry():
                await (await self._present(entry.question_id)).check()
            case FileEntry():
                await self._attach(entry)
            case TextForFileEntry() | JobsEntry() | StudiesEntry() | DateEntry():
                raise ObstacleError("not_on_page")

    async def _write_phone(self, entry: PhoneEntry) -> None:
        phone = await self._present(entry.question_id)
        await phone.fill(entry.number)
        if without_spaces(await phone.input_value()) != entry.number:
            raise ObstacleError("not_taken")

    async def _choose_place(self, entry: PlaceEntry) -> None:
        box = await self._present(entry.question_id)
        city = entry.parts[0][0]
        async with self._page.expect_response(
            lambda response: asks_for(response.url, city), timeout=self._load_milliseconds
        ):
            await box.fill(city)
            # The page searches once a key is pressed, not when the text changes.
            await box.press("End")
        await self._form.locator(".dropdown-loading-results").wait_for(state="hidden")
        options = self._form.locator(".dropdown-location")
        offered = [plain(text) for text in await options.all_text_contents()]
        try:
            found = the_place_among(offered, entry.parts)
        except ObstacleError:
            # Leaving the field empties it.
            await box.blur()
            raise
        await options.nth(offered.index(found)).click()
        if plain(await box.input_value()) != found:
            raise ObstacleError("not_taken")

    async def _choose(self, entry: ChoiceEntry) -> None:
        field = await self._present(entry.question_id)
        if await field.evaluate("(field) => field.tagName") == "SELECT":
            await self._choose_from_list(field, entry)
            return
        named = self._page.locator(f"[name={quoted(entry.question_id)}]")
        question = self._form.locator(_QUESTIONS).filter(has=named)
        boxes = question.locator(_BOXES)
        offered = [plain(text) for text in await boxes.evaluate_all(_WORDS_OF_BOXES)]
        for choice in entry.choices:
            await boxes.nth(_position(choice.label, offered)).check()
        if entry.free_text is not None:
            await self._write_into(question.locator("input[type=text]"), entry.free_text)

    async def _choose_from_list(self, field: Locator, entry: ChoiceEntry) -> None:
        [choice] = entry.choices
        offered = [plain(text) for text in await field.locator("option").all_text_contents()]
        await field.select_option(index=_position(choice.label, offered))

    async def _attach(self, entry: FileEntry) -> None:
        field = self._named(entry.question_id)
        if not await field.count():
            raise ObstacleError("not_on_page")
        await field.set_input_files(
            FilePayload(name=entry.name, mimeType=entry.media_type, buffer=entry.content)
        )
        read = self._form.locator(_RESUME_WAS_READ).locator("visible=true")
        await read.first.wait_for(timeout=self._load_milliseconds)
        # What the page took from the resume is not what was approved.
        await self._form.locator(_FILLED_IN_FROM_THE_RESUME).evaluate_all(_EMPTY)

    async def _present(self, name: str) -> Locator:
        field = self._named(name).locator("visible=true").first
        if not await field.count():
            raise ObstacleError("not_on_page")
        return field

    def _named(self, name: str) -> Locator:
        return self._form.locator(f"[name={quoted(name)}]:not([type=hidden])")


def _position(label: str, offered: Sequence[str]) -> int:
    wanted = plain(label)
    if offered.count(wanted) != 1:
        raise ObstacleError("not_offered", tuple(filter(None, offered)))
    return offered.index(wanted)
