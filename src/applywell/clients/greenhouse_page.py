"""The page where an application to a Greenhouse job is filled in, as a person would fill it in."""

import re
from collections.abc import Mapping, Sequence
from importlib.resources import files
from typing import Final

from playwright.async_api import FilePayload, Locator, Request, Response
from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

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
from applywell.clients.submission_gate import SiteTraffic
from applywell.schemas.form_entries import (
    ChoiceEntry,
    EntryProblem,
    FileEntry,
    FormEntry,
    JobRow,
    JobsEntry,
    PhoneEntry,
    PlaceEntry,
    StudiesEntry,
    StudyRow,
    TextEntry,
    TextForFileEntry,
    TickEntry,
)
from applywell.schemas.job_boards import JobBoardAddress
from applywell.schemas.resume_facts import PartialDate
from applywell.schemas.submission_states import SendingOutcome, Stop, StopReason

_ADDRESS: Final = "https://job-boards.greenhouse.io/embed/job_app?for={board}&token={job_id}"
_READ_FIELDS: Final = files("applywell.clients").joinpath("greenhouse_page.js").read_text("utf-8")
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


class _Refusal(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    code: str
    message: str = ""
    security_code_recipient: str | None = None


class _SentApplication(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    job_application: dict[str, JsonValue]


class GreenhousePage(ApplicationPage):
    @property
    def _traffic(self) -> SiteTraffic:
        return _TRAFFIC

    @property
    def _reads_fields(self) -> str:
        return _READ_FIELDS

    @property
    def _button(self) -> Locator:
        return self._form.locator("[type=submit]")

    @property
    def _objection(self) -> Locator:
        return self._form.locator("[aria-invalid=true]")

    def _address(self, board: JobBoardAddress, job_id: str) -> str:
        return _ADDRESS.format(board=board.name, job_id=job_id)

    async def _become_ready(self) -> None:
        await self._page.wait_for_function(_TAKES_INPUT, timeout=self._load_milliseconds)

    def _question_of(self, field_id: str) -> str:
        named = (question for part, question in _PARTS_OF_QUESTIONS if part.fullmatch(field_id))
        return next(named, field_id.removesuffix("-freeform"))

    async def _verdict(self, response: Response) -> SendingOutcome | Stop:
        return "sent" if response.ok else await self._refusal(response)

    async def _refusal(self, response: Response) -> SendingOutcome | Stop:
        try:
            refusal = _Refusal.model_validate_json(await response.body())
        except ValidationError:
            # A server that failed may have kept the application all the same.
            return Stop(reason="refused") if response.status in CLIENT_ERRORS else "unconfirmed"
        if refusal.security_code_recipient is not None:
            return Stop(reason="security_code")
        reason = _REFUSALS.get(refusal.code, "refused")
        if reason != "answers_refused":
            return Stop(reason=reason)
        named = {name.strip() for name in refusal.message.split(",")}
        problems = tuple(
            EntryProblem(
                question_id=self._question_of(field.id), obstacle="not_taken", asked=field.label
            )
            for field in await self.fields()
            if field.id in named
        )
        return Stop(reason=reason, problems=problems)

    async def _make(self, entry: FormEntry) -> None:
        match entry:
            case TextEntry():
                await self._write(entry.question_id, entry.text)
            case TextForFileEntry():
                await self._write_instead_of_file(entry)
            case PhoneEntry():
                await self._write_phone(entry)
            case PlaceEntry():
                await self._choose_place(entry)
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
        await self._write_into(await self._present(field_id), text)

    async def _write_instead_of_file(self, entry: TextForFileEntry) -> None:
        opens = self._page.get_by_test_id(f"{entry.question_id}-text")
        if not await opens.count():
            raise ObstacleError("not_on_page")
        await opens.click()
        field_id = f"{entry.question_id}_text"
        await self._field(field_id).wait_for()
        await self._write(field_id, entry.text)

    async def _write_phone(self, entry: PhoneEntry) -> None:
        phone = await self._present(entry.question_id)
        await phone.fill(entry.number)
        if without_spaces(await phone.input_value()) != entry.number:
            raise ObstacleError("not_taken")
        country = self._field(_COUNTRY_CODE)
        if not await country.count():
            return
        # The page takes the country from the number itself.
        codes = "|".join(
            re.escape(entry.number[:length]) for length in range(2, _LONGEST_COUNTRY_CODE + 1)
        )
        own_code = re.compile(rf"^\s*({codes})\s*$")
        await self._chosen(country).filter(has_text=own_code).wait_for()

    async def _choose_place(self, entry: PlaceEntry) -> None:
        box = await self._present(_PLACE)
        # Only the name of a city finds anything.
        await self._search(box, entry.parts[0][0])
        options = self._options(_PLACE)
        try:
            found = the_place_among(await self._texts(options), entry.parts)
        except ObstacleError:
            await box.press("Escape")
            raise
        await self._pick(box, options, found)

    async def _choose_all(self, entry: ChoiceEntry) -> None:
        boxes = self._boxes(entry.question_id)
        if await boxes.count():
            for choice in entry.choices:
                await self._tick(boxes.and_(self._page.locator(f"[value={quoted(choice.id)}]")))
            return
        box = await self._present(entry.question_id)
        for choice in entry.choices:
            await self._choose(entry.question_id, choice.label)
        if await self._chosen(box).count() != len(entry.choices):
            raise ObstacleError("not_taken")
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
            if (wanted := plain(name).casefold()) in offered:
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
        async with self._page.expect_response(lambda response: asks_for(response.url, text)):
            await box.fill(text)
        shell = self._page.locator(".select-shell").filter(has=box)
        await shell.locator(".select__menu-notice--loading").wait_for(state="hidden")

    async def _pick(self, box: Locator, options: Locator, label: str) -> None:
        offered = await self._texts(options)
        wanted = plain(label)
        if wanted not in offered:
            await box.press("Escape")
            raise ObstacleError("not_offered", offered)
        await options.nth(offered.index(wanted)).click()
        if wanted not in await self._texts(self._chosen(box)):
            raise ObstacleError("not_taken")

    async def _tick(self, box: Locator) -> None:
        if await box.count() != 1:
            raise ObstacleError("not_on_page")
        await box.check()

    async def _attach(self, entry: FileEntry) -> None:
        field = await self._present(entry.question_id)
        await field.set_input_files(
            FilePayload(name=entry.name, mimeType=entry.media_type, buffer=entry.content)
        )
        # The page sends the file away at once, and shows its name when that has worked.
        upload = self._page.locator(
            f"[aria-labelledby={quoted(f'upload-label-{entry.question_id}')}]"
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
            raise ObstacleError("not_on_page")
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
            raise ObstacleError("not_on_page")
        return field

    def _field(self, field_id: str) -> Locator:
        return self._page.locator(f"[id={quoted(field_id)}]")

    def _boxes(self, name: str) -> Locator:
        return self._page.locator(f"input[name={quoted(name)}]")

    def _options(self, field_id: str) -> Locator:
        listed = f"react-select-{field_id}-listbox"
        return self._page.locator(f"[id={quoted(listed)}] [role=option]")

    async def _texts(self, found: Locator) -> list[str]:
        return [plain(text) for text in await found.all_inner_texts()]

    def _chosen(self, box: Locator) -> Locator:
        control = self._page.locator(".select__control").filter(has=box)
        return control.locator(".select__single-value, .select__multi-value__label")


def _is_an_application(request: Request) -> bool:
    try:
        _SentApplication.model_validate_json(request.post_data_buffer or b"")
    except ValidationError:
        return False
    return True


_TRAFFIC: Final = SiteTraffic(
    servers="greenhouse.io",
    is_an_application=_is_an_application,
    # Files go to the storage of another company.
    is_an_upload=lambda _: False,
)
