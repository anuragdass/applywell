"""The page where an application is filled in, as a person would fill it in, on whatever site."""

import asyncio
import json
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Sequence
from typing import ClassVar, Final, Literal
from urllib.parse import parse_qsl, urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Locator, Page, Request, Response, Route
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from pydantic import TypeAdapter

from applywell.clients.submission_gate import SiteTraffic, SubmissionGate, keep_back
from applywell.schemas.form_entries import EntryObstacle, EntryProblem, FormEntry, PageField
from applywell.schemas.job_boards import JobBoardAddress
from applywell.schemas.place_names import folded_place_name
from applywell.schemas.submission_states import SendingOutcome, Stop

CLIENT_ERRORS: Final = range(400, 500)
_LOCKED: Final = ":disabled, [aria-disabled=true]"
_FIELDS: TypeAdapter[tuple[PageField, ...]] = TypeAdapter(tuple[PageField, ...])


class FormNotThereError(Exception):
    pass


class ObstacleError(Exception):
    def __init__(self, obstacle: EntryObstacle, offered: Sequence[str] = ()) -> None:
        super().__init__(obstacle)
        self.obstacle = obstacle
        self.offered = tuple(offered)


class ApplicationPage(ABC):
    _FORM_AT: ClassVar[str] = "#application-form"

    def __init__(self, page: Page, *, step_seconds: float, load_seconds: float) -> None:
        self._page = page
        self._form = page.locator(self._FORM_AT)
        self._gate = SubmissionGate(page, self._traffic)
        self._load_seconds = load_seconds
        self._load_milliseconds = load_seconds * 1000
        page.set_default_timeout(step_seconds * 1000)

    async def open(self, board: JobBoardAddress, job_id: str) -> None:
        await self._gate.close()
        await self._page.goto(self._address(board, job_id), timeout=self._load_milliseconds)
        if not await self._shows_a_form():
            raise FormNotThereError("the page shows no form to apply with")
        await self._become_ready()

    async def fill(self, entries: Sequence[FormEntry]) -> tuple[EntryProblem, ...]:
        """Enters everything, and reports what the page did not take or asks for besides."""
        problems = [problem for entry in entries if (problem := await self._enter(entry))]
        reported = {problem.question_id for problem in problems}
        for field in await self.fields():
            question_id = self._question_of(field.id)
            if field.required and not field.filled and question_id not in reported:
                problems.append(
                    EntryProblem(question_id=question_id, obstacle="unanswered", asked=field.label)
                )
        return tuple(problems)

    async def send(self, begin: Callable[[], Awaitable[bool]]) -> SendingOutcome | Stop | None:
        """Presses the button once. What was entered leaves the browser only after `begin` has said
        yes, and None means that it said no."""
        async with self._gate.expecting() as application:
            try:
                await self._press()
                await self._wait_for_a_reaction(application)
            except PlaywrightTimeoutError:
                if await self._button.is_disabled():
                    return Stop(reason="captcha")
                raise
            if not application.done():
                return await self._why_nothing_left()
            route = application.result()
            if not await begin():
                await keep_back(route)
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
                    await keep_back(route)
                    return None
                outcome = await self._outcome_of(route)
            if not isinstance(outcome, Stop):
                return outcome
            refusal = outcome

    def sends_an_application(self, request: Request) -> bool:
        return self._traffic.sends_an_application(request)

    async def fields(self) -> tuple[PageField, ...]:
        return _FIELDS.validate_python(await self._page.evaluate(self._reads_fields))

    @property
    @abstractmethod
    def _traffic(self) -> SiteTraffic: ...

    @property
    @abstractmethod
    def _reads_fields(self) -> str:
        """A script that lists the fields of the page."""

    @property
    @abstractmethod
    def _button(self) -> Locator: ...

    @property
    @abstractmethod
    def _objection(self) -> Locator:
        """What appears when the page keeps the application back."""

    @abstractmethod
    def _address(self, board: JobBoardAddress, job_id: str) -> str: ...

    async def _shows_a_form(self) -> bool:
        return await self._form.count() > 0

    @abstractmethod
    async def _become_ready(self) -> None: ...

    async def _press(self) -> None:
        await self._button.click(no_wait_after=True)

    @abstractmethod
    def _question_of(self, field_id: str) -> str: ...

    @abstractmethod
    async def _make(self, entry: FormEntry) -> None:
        """Enters one answer, or raises an ObstacleError."""

    @abstractmethod
    async def _verdict(self, response: Response) -> SendingOutcome | Stop: ...

    async def _enter(self, entry: FormEntry) -> EntryProblem | None:
        try:
            await self._make(entry)
        except ObstacleError as error:
            return EntryProblem(
                question_id=entry.question_id, obstacle=error.obstacle, offered=error.offered
            )
        except PlaywrightTimeoutError:
            return EntryProblem(question_id=entry.question_id, obstacle="not_taken")
        return None

    async def _wait_for_a_reaction(self, application: asyncio.Future[Route]) -> None:
        objected = asyncio.ensure_future(self._objection.first.wait_for(timeout=0))
        reactions: set[asyncio.Future[Route] | asyncio.Future[None]] = {application, objected}
        try:
            await asyncio.wait(
                reactions,
                timeout=self._load_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            objected.cancel()
            await asyncio.gather(objected, return_exceptions=True)

    async def _why_nothing_left(self) -> Stop:
        problems = tuple(
            EntryProblem(
                question_id=self._question_of(field.id),
                obstacle="not_taken" if field.filled else "unanswered",
                asked=field.label,
            )
            for field in await self.fields()
            if field.refused
        )
        if problems:
            return Stop(reason="page_differs", problems=problems)
        # Without a mistake to correct, a page locks its button while it checks who is pressing.
        is_checking = await self._button.and_(self._page.locator(_LOCKED)).count()
        return Stop(reason="captcha" if is_checking else "no_reaction")

    async def _outcome_of(self, route: Route) -> SendingOutcome | Stop:
        try:
            await route.fallback()
            async with asyncio.timeout(self._load_seconds):
                response = await route.request.response()
                return "unconfirmed" if response is None else await self._verdict(response)
        except PlaywrightError, TimeoutError:
            return "unconfirmed"

    async def _write_into(self, field: Locator, text: str) -> None:
        longest = await field.get_attribute("maxlength")
        if longest and _length_in_a_page(text) > int(longest):
            raise ObstacleError("too_long")
        await field.fill(text)
        if await field.input_value() != text:
            raise ObstacleError("not_taken")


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


def asks_for(address: str, text: str) -> bool:
    return any(value == text for _, value in parse_qsl(urlsplit(address).query))


def quoted(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def plain(text: str) -> str:
    return " ".join(text.split())


def without_spaces(text: str) -> str:
    return "".join(text.split())


def position_among(offered: Sequence[str], label: str) -> int:
    wanted = plain(label)
    if offered.count(wanted) != 1:
        raise ObstacleError("not_offered", tuple(filter(None, offered)))
    return offered.index(wanted)


def the_place_among(offered: Sequence[str], parts: Sequence[Sequence[str]]) -> str:
    """The only one that has the same city and, in their order, the other parts of the place. One
    that adds nothing to them is the closest, and so is one that adds only the city's district."""
    additions = {
        name: added for name in offered if (added := _what_it_adds(name, parts)) is not None
    }
    exact = [name for name, added in additions.items() if not added]
    fitting = {folded_place_name(name): name for name in reversed(exact or list(additions))}
    if len(fitting) != 1:
        raise ObstacleError("not_offered", offered)
    return fitting.popitem()[1]


def _what_it_adds(name: str, parts: Sequence[Sequence[str]]) -> tuple[str, ...] | None:
    """None when it is another place."""
    city, *others = [folded_place_name(part) for part in name.split(",")]
    wanted_city, *wanted = [set(map(folded_place_name, spellings)) for spellings in parts]
    region_is_known = len(wanted) > 1
    if city not in wanted_city:
        return None
    added: list[str] = []
    for part in others:
        if wanted and part in wanted[0]:
            wanted.pop(0)
        elif not (region_is_known and part.startswith(city)):
            added.append(part)
    return None if wanted else tuple(added)


def _length_in_a_page(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2
