"""The page where an application to an Ashby job is filled in, as a person would fill it in."""

import asyncio
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from importlib.resources import files
from typing import ClassVar, Final
from urllib.parse import parse_qsl, urlsplit

from playwright.async_api import FilePayload, JSHandle, Locator, Request, Response, Route
from pydantic import ValidationError

from applywell.clients.application_page import (
    CLIENT_ERRORS,
    ApplicationPage,
    ObstacleError,
    plain,
    position_among,
    quoted,
    the_place_among,
)
from applywell.clients.ashby import application_address
from applywell.clients.ashby_form import TEXTING_CONSENT, WHATSAPP_CONSENT
from applywell.clients.submission_gate import SiteTraffic
from applywell.schemas.ashby_form import (
    AshbyFormResult,
    AshbyReply,
    AshbyRequest,
    AshbySubmission,
    AshbySubmissionReply,
)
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

_SCRIPTS: Final = files("applywell.clients")
_READ_FIELDS: Final = _SCRIPTS.joinpath("ashby_page.js").read_text("utf-8")
_WATCH_FOR_A_NOTICE: Final = _SCRIPTS.joinpath("ashby_put_off.js").read_text("utf-8")
_PART: Final = ".ashby-application-form"
_TEXT_FIELD: Final = f"{_PART}-input-text, {_PART}-input-textarea"
_BOX_LABELS: Final = (
    f"{_PART}-input-radio-group-option-label, {_PART}-input-checkbox-group-option-label"
)
_POPUP: Final = f"{_PART}-input-autocomplete-popup"
_YES_NO: Final = f"{_PART}-input-yesno-option"
_REJECTED_VALUE: Final = "[class*='_validationError_']"
_STILL_SAVING: Final = "please try again when they're finished"
_CAPTCHA_FAILED: Final = "There was a problem verifying this submission with CAPTCHA"
_CHALLENGE: Final = "iframe[src*='/recaptcha/'][src*='/bframe']"
_NO_SUCH_JOB: Final = "Job not found"

_SEARCH_FOR_PLACES: Final = "ApiAutocompleteGeoLocation"
_SAVES_OF_CONSENT: Final[Mapping[str, str]] = {
    "ApiSubmitCandidateTextingConsent": TEXTING_CONSENT,
    "ApiSubmitCandidateWhatsAppConsent": WHATSAPP_CONSENT,
}
_SAVES_OF_FIELDS: Final = frozenset(
    {"ApiSetFormValue", "ApiSetFormValueToFile", "ApiAddManyFilesToFormValue"}
)
_FILLING_IN: Final = frozenset(
    {
        *_SAVES_OF_FIELDS,
        *_SAVES_OF_CONSENT,
        _SEARCH_FOR_PLACES,
        "ApiCreateFileUploadHandle",
        "ApiRemoveFileFromFormValue",
    }
)
_APPLICATIONS: Final = frozenset(
    {
        "ApiSubmitSingleApplicationFormAction",
        "ApiSubmitMultipleFormsAction",
        "ApiSubmitApplicationFormAction",
    }
)
_ACCEPTED: Final = "FormSubmitSuccess"
_SEEMS_AUTOMATED: Final = "RECAPTCHA_SCORE_BELOW_THRESHOLD"


def _operation(request: Request) -> str:
    return dict(parse_qsl(urlsplit(request.url).query)).get("op", "")


_TRAFFIC: Final = SiteTraffic(
    servers="ashbyhq.com",
    is_an_application=lambda request: _operation(request) in _APPLICATIONS,
    is_an_upload=lambda request: _operation(request) in _FILLING_IN,
)


class AshbyPage(ApplicationPage):
    _FORM_AT: ClassVar[str] = "#form"
    _put_off: JSHandle

    @property
    def _traffic(self) -> SiteTraffic:
        return _TRAFFIC

    @property
    def _reads_fields(self) -> str:
        return _READ_FIELDS

    @property
    def _button(self) -> Locator:
        return self._form.locator(f"{_PART}-submit-button")

    @property
    def _objection(self) -> Locator:
        # The page always holds the frame of the challenge, and shows it only to ask something.
        challenge = self._page.locator(_CHALLENGE).locator("visible=true")
        return self._page.get_by_text(_CAPTCHA_FAILED).or_(challenge)

    def _address(self, board: JobBoardAddress, job_id: str) -> str:
        return application_address(board.name, job_id)

    async def _shows_a_form(self) -> bool:
        loaded = self._button.or_(self._page.get_by_text(_NO_SUCH_JOB, exact=True))
        await loaded.first.wait_for(timeout=self._load_milliseconds)
        return await self._button.count() > 0

    async def _become_ready(self) -> None:
        await self._page.wait_for_load_state("load", timeout=self._load_milliseconds)

    def _question_of(self, field_id: str) -> str:
        return field_id

    async def _press(self) -> None:
        # Watched from before the press, since the notice can be gone a moment after it.
        self._put_off = await self._page.evaluate_handle(_WATCH_FOR_A_NOTICE, _STILL_SAVING)
        await super()._press()

    async def _wait_for_a_reaction(self, application: asyncio.Future[Route]) -> None:
        pressing = asyncio.ensure_future(self._press_again_once_saved())
        try:
            await super()._wait_for_a_reaction(application)
        finally:
            pressing.cancel()
            await asyncio.wait([pressing])
        if not application.done() and not pressing.cancelled():
            pressing.result()

    async def _press_again_once_saved(self) -> None:
        """The page takes no press while it saves an answer, which it also does for the field that
        the press leaves."""
        while True:
            await self._put_off.evaluate("notice => notice.gone")
            await self._press()

    async def _why_nothing_left(self) -> Stop:
        found = await super()._why_nothing_left()
        if found.problems or not await self._objection.count():
            return found
        return Stop(reason="captcha")

    async def _verdict(self, response: Response) -> SendingOutcome | Stop:
        try:
            reply = AshbySubmissionReply.model_validate_json(await response.body())
        except ValidationError:
            # A server that failed may have kept the application all the same.
            return Stop(reason="refused") if response.status in CLIENT_ERRORS else "unconfirmed"
        kinds = {error.extensions.ashby_error_type for error in reply.errors}
        if _SEEMS_AUTOMATED in kinds:
            return Stop(reason="captcha")
        if reply.errors:
            return "unconfirmed" if None in kinds else Stop(reason="refused")
        return _judged(reply.data.submission) if reply.data else "unconfirmed"

    async def _make(self, entry: FormEntry) -> None:
        match entry:
            case TextEntry():
                await self._write(entry.question_id, entry.text)
            case DateEntry():
                await self._pick_day(entry)
            case PlaceEntry():
                await self._choose_place(entry)
            case ChoiceEntry() if entry.question_id in _SAVES_OF_CONSENT.values():
                await self._consent(entry)
            case ChoiceEntry():
                await self._choose(entry)
            case FileEntry():
                await self._attach(entry)
            case PhoneEntry() | TickEntry() | TextForFileEntry() | JobsEntry() | StudiesEntry():
                raise ObstacleError("not_on_page")

    async def _write(self, question_id: str, text: str) -> None:
        question = await self._present(question_id)
        async with self._kept(question_id):
            await self._write_into(question.locator(_TEXT_FIELD), text)
            if await question.locator(_REJECTED_VALUE).count():
                raise ObstacleError("not_taken")

    async def _pick_day(self, entry: DateEntry) -> None:
        question = await self._present(entry.question_id)
        field = question.locator(f"{_PART}-input-date")
        async with self._kept(entry.question_id):
            await self._write_into(field, entry.day.strftime("%m/%d/%Y"))
        # The calendar stays open over the next question.
        await field.press("Escape")

    async def _choose_place(self, entry: PlaceEntry) -> None:
        box = (await self._present(entry.question_id)).get_by_role("combobox")
        name = entry.parts[0][0]
        async with self._page.expect_response(
            lambda response: _searches_for(response.request, name),
            timeout=self._load_milliseconds,
        ):
            await box.fill(name)
        await self._page.locator(f"{_POPUP}-loading").wait_for(state="hidden")
        offered = await self._offered()
        try:
            found = the_place_among(offered, entry.parts)
        except ObstacleError:
            await box.press("Escape")
            # Leaving the field empties it.
            await box.blur()
            raise
        await self._take(entry.question_id, box, offered.index(found), found)

    async def _choose(self, entry: ChoiceEntry) -> None:
        question = await self._present(entry.question_id)
        if await question.get_by_role("combobox").count():
            await self._choose_from_list(question, entry)
            return
        buttons = question.locator(f"{_YES_NO}, {_BOX_LABELS}")
        offered = [plain(text) for text in await buttons.all_text_contents()]
        for choice in entry.choices:
            position = position_among(offered, choice.label)
            async with self._kept(entry.question_id):
                await buttons.nth(position).click()

    async def _choose_from_list(self, question: Locator, entry: ChoiceEntry) -> None:
        [choice] = entry.choices
        box = question.get_by_role("combobox")
        await question.get_by_role("button").click()
        await self._page.locator(f"{_POPUP}-result").first.wait_for()
        offered = await self._offered()
        try:
            position = position_among(offered, choice.label)
        except ObstacleError:
            await box.press("Escape")
            raise
        await self._take(entry.question_id, box, position, offered[position])

    async def _offered(self) -> list[str]:
        options = self._page.locator(f"{_POPUP}-result")
        return [plain(text) for text in await options.all_text_contents()]

    async def _take(self, question_id: str, box: Locator, position: int, name: str) -> None:
        async with self._kept(question_id):
            await self._page.locator(f"{_POPUP}-result").nth(position).click()
        if plain(await box.input_value()) != name:
            raise ObstacleError("not_taken")

    async def _consent(self, entry: ChoiceEntry) -> None:
        [choice] = entry.choices
        value = "given" if choice.label == "Yes" else "notGiven"
        # The question about text messages has no name when it is the only one of the two.
        named = (
            "[name=whatsAppConsent]"
            if entry.question_id == WHATSAPP_CONSENT
            else ":not([name=whatsAppConsent])"
        )
        asked = self._form.locator(f"{_PART}-texting-consent-description label")
        answer = asked.filter(has=self._page.locator(f"input[value={value}]{named}"))
        if not await answer.count():
            raise ObstacleError("not_on_page")
        async with self._kept(entry.question_id):
            await answer.click()

    async def _attach(self, entry: FileEntry) -> None:
        question = await self._present(entry.question_id)
        async with self._kept(entry.question_id):
            await question.locator("input[type=file]").set_input_files(
                FilePayload(name=entry.name, mimeType=entry.media_type, buffer=entry.content)
            )

    @asynccontextmanager
    async def _kept(self, question_id: str) -> AsyncGenerator[None]:
        """Ashby saves each answer when it is entered, and sends what it saved. The page goes on
        showing an answer that could not be saved."""
        async with self._page.expect_response(
            lambda response: _question_saved_by(response.request) == question_id,
            timeout=self._load_milliseconds,
        ) as saving:
            yield
        response = await saving.value
        try:
            reply = AshbyReply.model_validate_json(await response.body())
        except ValidationError as error:
            raise ObstacleError("not_taken") from error
        if reply.errors or not response.ok:
            raise ObstacleError("not_taken")

    async def _present(self, question_id: str) -> Locator:
        question = self._form.locator(f"[data-field-path={quoted(question_id)}]")
        if not await question.count():
            raise ObstacleError("not_on_page")
        return question


def _question_saved_by(request: Request) -> str | None:
    operation = _operation(request)
    if operation in _SAVES_OF_FIELDS:
        return AshbyRequest.model_validate_json(request.post_data or "").variables.path
    return _SAVES_OF_CONSENT.get(operation)


def _searches_for(request: Request, name: str) -> bool:
    if _operation(request) != _SEARCH_FOR_PLACES:
        return False
    return AshbyRequest.model_validate_json(request.post_data or "").variables.text == name


def _judged(submission: AshbySubmission) -> SendingOutcome | Stop:
    application = submission.application_form_result
    if application.typename != _ACCEPTED:
        return Stop(reason="answers_refused", problems=_what_is_wrong(application))
    if any(survey.typename != _ACCEPTED for survey in submission.survey_form_results):
        return "unconfirmed"
    if submission.messages and submission.messages.block_message_for_candidate_html:
        return Stop(reason="refused")
    return "sent"


def _what_is_wrong(form: AshbyFormResult) -> tuple[EntryProblem, ...]:
    asked = {entry.id: entry.field for section in form.sections for entry in section.field_entries}
    wrong = (asked.get(error.field_entry_id or "") for error in form.form_errors)
    return tuple(
        EntryProblem(question_id=field.path, obstacle="not_taken", asked=field.title)
        for field in wrong
        if field
    )
