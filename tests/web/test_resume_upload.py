import asyncio
import logging
import re
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import suppress
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi.routing import iter_route_contexts
from pydantic import SecretStr
from sqlalchemy import exc

from applywell.config import Settings
from applywell.db import resumes
from applywell.db.connection import Database
from applywell.schemas.career import CAREER_KINDS
from applywell.schemas.resumes import MEBIBYTE, ResumeProblem
from applywell.schemas.stored_resumes import (
    RESUME_FAILURES,
    ReadingWait,
    ResumeClaim,
    ResumeFailure,
    ResumeState,
    ResumeSummary,
)
from applywell.services.rate_limit import AttemptLimitsUnavailableError
from applywell.services.resume_facts import NoFactsFoundError
from applywell.services.resume_reading import read_claimed_resume, record_breakage
from applywell.services.resumes import keep_resume
from applywell.web.app import MAX_UPLOAD_BYTES, create_app
from applywell.web.application_paths import APPLICATION_PATH
from applywell.web.career_form import NAME_BOXES
from applywell.web.file_rules import RESUME_FILE, shown_size
from applywell.web.journey import Journey
from applywell.web.middleware.body_limit import UploadRefusal, UploadRefusedError
from applywell.web.resume_wording import (
    NO_FILE,
    ONE_FILE,
    REPLACED_MEANWHILE,
    STATE_SENTENCES,
    UNRECEIVED,
    failure_sentence,
    refusal_sentence,
)
from applywell.web.routes import applications, resume
from applywell.web.routes.correct import CORRECT_PATH
from applywell.web.setup_steps import JOB_PREFERENCES, RESUME
from tests.conftest import delete_account, eventually
from tests.services.reading_samples import ANSWER, FILES, ITEMS, stored_reading
from tests.services.resume_facts.fake_model import UseModel, items_reply, reply
from tests.web.conftest import RunningApp, running_app
from tests.web.markup import element, elements
from tests.web.resume_uploads import (
    CONTENT_TYPE,
    HTMX,
    PATH,
    PDF,
    SHOWN_RESUME,
    WORD,
    Part,
    account_of,
    answer_before_the_end,
    form_body,
    raw_upload,
    read_answer,
    remove_shown,
    resume_part,
    send_file,
    send_parts,
    send_slowly,
    stored,
)
from tests.web.test_account_isolation import OTHER_EMAIL

LIMIT = RESUME_FILE.max_bytes


def shown(page: str) -> str:
    text = re.sub(r"<[^>]+>", " ", page).replace("&#34;", '"').replace("&#39;", "'")
    return " ".join(text.split())


def sized(size: int) -> bytes:
    return PDF + b" " * (size - len(PDF))


def assert_refused(response: httpx2.Response, sentence: str, status: int = 422) -> None:
    assert response.status_code == status
    assert sentence in shown(response.text)
    assert element(response.text, "resume").attributes["aria-invalid"] == "true"


def test_every_reason_and_state_has_its_own_sentence() -> None:
    sentences = {failure_sentence(failure) for failure in RESUME_FAILURES}
    assert len(sentences) == len(RESUME_FAILURES)
    assert set(STATE_SENTENCES) == set(ResumeState)
    sentences = {refusal_sentence(UploadRefusedError(refusal)) for refusal in UploadRefusal}
    assert len(sentences) == len(UploadRefusal)


@pytest.mark.parametrize(("size", "text"), [(1, "1 KB"), (1023 * 1024, "1023 KB")])
def test_a_size_is_said_in_kilobytes(size: int, text: str) -> None:
    assert shown_size(size) == text


def test_a_size_from_a_megabyte_on_is_said_in_megabytes() -> None:
    assert shown_size(MEBIBYTE) == "1 MB"
    assert shown_size(LIMIT - MEBIBYTE // 2) == "9.5 MB"


async def test_a_new_person_is_asked_for_a_resume_between_basics_and_work(
    app: RunningApp,
) -> None:
    async with app.signed_in_client() as (client, _):
        await app.complete_basics()
        start = await client.get("/setup")
        page = (await client.get(PATH)).text

    assert start.headers["location"] == PATH
    assert "step 2 of 4" in page
    assert "Skip for now" in page
    assert "Remove this resume" not in page
    assert element(page, "resume").attributes["accept"] == ",".join(RESUME_FILE.accept)


async def test_a_sent_file_is_stored_shown_and_leads_to_the_next_step(app: RunningApp) -> None:
    await app.complete_basics()
    async with app.signed_in_client() as (client, token):
        sent = await send_file(client, token, sized(3 * 1024), "Meera Inventedson.pdf")
        landed = await client.get(sent.headers["location"])
        page = shown((await client.get(PATH)).text)

    assert (sent.status_code, sent.headers["location"]) == (303, "/setup")
    assert landed.headers["location"] == "/setup/work-eligibility"
    assert "Meera Inventedson.pdf 3 KB Waiting to be read. This can take a while." in page
    assert "Continue" in page
    assert "Skip for now" not in page


async def test_a_file_sent_by_the_control_asks_the_browser_to_move_on(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        response = await send_file(client, token, headers=HTMX)

    assert (response.status_code, response.headers["HX-Redirect"]) == (204, "/setup")
    assert await stored(app) is not None


async def test_the_control_is_answered_with_the_form_alone(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        response = await send_file(client, token, b"plain words", "cv.pdf", headers=HTMX)

    assert_refused(response, RESUME_FILE.wrong_kind)
    assert "<html" not in response.text
    assert "“cv.pdf” was not kept" in response.text


async def test_a_new_file_replaces_the_earlier_one_and_removing_it_leaves_nothing(
    app: RunningApp,
) -> None:
    async with app.signed_in_client() as (client, token):
        await send_file(client, token, PDF, "first.pdf")
        await send_file(client, token, WORD, "second.docx")
        replaced = await stored(app)
        page = (await client.get(PATH)).text
        removed = await remove_shown(client, token)
        again = await remove_shown(client, token)
        empty = (await client.get(PATH)).text

    assert replaced is not None
    assert (replaced.file_name, replaced.format) == ("second.docx", "docx")
    confirmation = page.index("Remove this resume")
    assert page.rindex("<details", 0, confirmation) < page.index("resume-remove-form")
    assert (removed.status_code, removed.headers["location"]) == (303, PATH)
    assert again.status_code == 303
    assert await stored(app) is None
    assert "Skip for now" in empty


async def test_removing_a_file_replaced_meanwhile_keeps_the_new_one_and_says_so(
    app: RunningApp,
) -> None:
    async with app.signed_in_client() as (client, token):
        await send_file(client, token, PDF, "first.pdf")
        seen = SHOWN_RESUME.search((await client.get(PATH)).text)
        assert seen
        await send_file(client, token, WORD, "second.docx")
        refused = await client.post(
            f"{PATH}/remove", data={"csrf_token": token, "resume_id": seen[1]}
        )
        page = shown((await client.get(refused.headers["location"])).text)

    assert refused.status_code == 303
    kept = await stored(app)
    assert kept is not None
    assert kept.file_name == "second.docx"
    assert REPLACED_MEANWHILE in page


async def test_nothing_is_said_of_a_new_file_when_none_is_stored(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, _):
        page = shown((await client.get(f"{PATH}?notice=not_removed")).text)

    assert REPLACED_MEANWHILE not in page


async def test_a_removal_that_names_no_file_removes_nothing(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        await send_file(client, token)
        response = await client.post(f"{PATH}/remove", data={"csrf_token": token})

    assert response.status_code == 422
    assert await stored(app) is not None


@pytest.mark.parametrize(
    "parts",
    [(), (resume_part(b"", ""),)],
    ids=["field left out", "nothing chosen"],
)
async def test_sending_without_a_file_asks_for_one(
    app: RunningApp, parts: tuple[Part, ...]
) -> None:
    async with app.signed_in_client() as (client, token):
        response = await send_parts(client, token, *parts)

    assert_refused(response, NO_FILE)
    assert await stored(app) is None


@pytest.mark.parametrize(
    ("content", "file_name", "sentence"),
    [
        (b"", "resume.pdf", RESUME_FILE.empty),
        (b"just words", "resume.pdf", RESUME_FILE.wrong_kind),
        (b"\x89PNG\r\n", "resume.docx", RESUME_FILE.wrong_kind),
        (
            b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1old",
            "resume.doc",
            failure_sentence(ResumeProblem.LEGACY_WORD),
        ),
        (
            b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + "EncryptedPackage".encode("utf-16-le"),
            "resume.docx",
            failure_sentence(ResumeProblem.ENCRYPTED),
        ),
    ],
    ids=["empty", "text as pdf", "picture as word", "old word", "password"],
)
async def test_an_unusable_file_is_refused_and_the_stored_one_stays(
    app: RunningApp, content: bytes, file_name: str, sentence: str
) -> None:
    async with app.signed_in_client() as (client, token):
        await send_file(client, token, PDF, "good.pdf")
        response = await send_file(client, token, content, file_name)

    assert_refused(response, sentence)
    kept = await stored(app)
    assert kept is not None
    assert kept.file_name == "good.pdf"


async def test_the_content_decides_the_kind_whatever_the_ending_says(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        response = await send_file(client, token, PDF, "resume.txt")

    assert response.status_code == 303
    kept = await stored(app)
    assert kept is not None
    assert kept.format == "pdf"


async def test_a_file_of_exactly_the_largest_size_is_taken(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        response = await send_file(client, token, sized(LIMIT))

    assert response.status_code == 303
    kept = await stored(app)
    assert kept is not None
    assert kept.size_bytes == LIMIT


@pytest.mark.parametrize("size", [LIMIT + 1, LIMIT + 2 * MEBIBYTE])
async def test_a_larger_file_is_refused_with_the_form(app: RunningApp, size: int) -> None:
    async with app.signed_in_client() as (client, token):
        response = await send_file(client, token, sized(size))

    assert_refused(response, RESUME_FILE.too_large)
    assert await stored(app) is None


async def test_a_body_without_a_length_is_taken(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        data = form_body(token, resume_part(sized(LIMIT)))

        async def chunks() -> AsyncGenerator[bytes]:
            for start in range(0, len(data), MEBIBYTE):
                yield data[start : start + MEBIBYTE]

        response = await client.post(PATH, content=chunks(), headers={"Content-Type": CONTENT_TYPE})

    assert "content-length" not in response.request.headers
    assert response.status_code == 303


async def test_an_endless_body_is_refused_as_soon_as_it_passes_the_limit(
    app: RunningApp,
) -> None:
    async with app.signed_in_client() as (client, token):
        data = form_body(token, resume_part(sized(LIMIT + MEBIBYTE)))[: MAX_UPLOAD_BYTES + 1]
        unfinished = f"{len(data):x}\r\n".encode() + data + b"\r\n"
        reader, writer = await raw_upload(app, client.cookies, unfinished, declared=None)
        try:
            answer = await read_answer(reader)
        finally:
            writer.close()

    assert answer.status == 422
    assert RESUME_FILE.too_large in shown(answer.text)
    assert await stored(app) is None


@pytest.mark.parametrize(
    ("sent_name", "kept_name"),
    [
        ("../../etc/passwd.pdf", "passwd.pdf"),
        ("C:\\Users\\meera\\cv.pdf", "cv.pdf"),
        ("<script>alert(1)</script>.pdf", "script>.pdf"),
        ("<img src=x>.pdf", "<img src=x>.pdf"),
        ("cv\u202efdp.exe.pdf", "cvfdp.exe.pdf"),
        ("a" * 1000 + ".pdf", "a" * 196 + ".pdf"),
        ("..", "resume.pdf"),
    ],
    ids=["path", "windows path", "script", "markup", "direction", "long", "dots"],
)
async def test_only_a_safe_name_is_kept_and_it_is_never_markup(
    app: RunningApp, sent_name: str, kept_name: str
) -> None:
    async with app.signed_in_client() as (client, token):
        response = await send_file(client, token, PDF, sent_name)
        page = (await client.get(PATH)).text

    assert response.status_code == 303
    kept = await stored(app)
    assert kept is not None
    assert kept.file_name == kept_name
    images = [item.attributes["src"] for item in elements(page) if item.tag == "img"]
    assert images == ["/static/logo.svg"]
    assert "<img src=x>" not in page
    assert "<script>alert" not in page


@pytest.mark.parametrize(
    "parts",
    [
        (resume_part(PDF, "a" * 5000 + ".pdf"),),
        tuple(resume_part() for _ in range(5)),
        (resume_part(), *(Part("extra", b"1") for _ in range(4))),
        (Part("resume", b"words instead of a file"),),
        (resume_part(), Part("note", b"x" * 2048)),
    ],
    ids=["name of 5000", "five files", "many fields", "text for a file", "large field"],
)
async def test_a_form_that_cannot_be_read_is_answered_with_the_form(
    app: RunningApp, parts: tuple[Part, ...]
) -> None:
    async with app.signed_in_client() as (client, token):
        response = await send_parts(client, token, *parts)

    assert_refused(response, UNRECEIVED)
    assert await stored(app) is None


async def test_two_files_at_once_are_refused(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        response = await send_parts(client, token, resume_part(), resume_part(WORD, "b.docx"))

    assert_refused(response, ONE_FILE)
    assert await stored(app) is None


async def test_the_same_file_sent_twice_at_once_is_kept_once(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        responses = await asyncio.gather(send_file(client, token), send_file(client, token))

    assert [response.status_code for response in responses] == [303, 303]
    assert await stored(app) is not None


async def claim(app: RunningApp) -> ResumeClaim:
    kept = await stored(app)
    assert kept is not None
    async with app.context.database.unit_of_work() as session:
        claimed = await resumes.claim_resume_reading(session, kept.id, 60)
    assert claimed is not None
    return claimed


async def replace_the_file(client: httpx2.AsyncClient, token: str) -> httpx2.Response:
    return await send_file(client, token, FILES["docx"], "new.docx")


async def remove_the_file(client: httpx2.AsyncClient, token: str) -> httpx2.Response:
    return await remove_shown(client, token)


@pytest.mark.parametrize("answer", [ANSWER, {}], ids=["gives facts", "gives none"])
@pytest.mark.parametrize("change", [replace_the_file, remove_the_file])
async def test_a_reading_of_a_file_replaced_or_removed_meanwhile_writes_nothing(
    app: RunningApp,
    use_model: UseModel,
    change: Callable[[httpx2.AsyncClient, str], Awaitable[httpx2.Response]],
    answer: dict[str, object],
) -> None:
    ai = app.settings.model_copy(
        update={"llm_model": "groq:openai/gpt-oss-120b", "llm_api_key": SecretStr("a-key")}
    )
    seen: list[str] = []
    changed: list[int] = []
    async with app.signed_in_client() as (client, token):
        await send_file(client, token, FILES["pdf"], "old.pdf")
        claimed = await claim(app)

        async def change_meanwhile() -> None:
            if changed:
                return
            seen.append(shown((await client.get(PATH)).text))
            changed.append((await change(client, token)).status_code)

        use_model(reply(answer), items_reply(*ITEMS), meanwhile=change_meanwhile)
        with suppress(NoFactsFoundError):
            await read_claimed_resume(claimed, database=app.context.database, settings=ai)
        page = await client.get(PATH)

    assert STATE_SENTENCES[ResumeState.BEING_READ] in seen[0]
    assert changed == [303]
    assert page.status_code == 200
    assert "old.pdf" not in page.text
    kept = await stored(app)
    if change is remove_the_file:
        assert kept is None
        return
    assert kept is not None
    assert STATE_SENTENCES[ResumeState.WAITING] in shown(page.text)
    reading = await stored_reading(app.context.database, kept.id)
    assert (reading.failure, reading.read_at, reading.facts, reading.extracted_text) == (
        None,
        None,
        None,
        None,
    )
    assert (reading.unfinished_claims, reading.leased_until) == (0, None)


async def put_back(claimed: ResumeClaim, app: RunningApp) -> None:
    await record_breakage(claimed, database=app.context.database, settings=app.settings)


async def wait_an_hour(claimed: ResumeClaim, app: RunningApp) -> None:
    async with app.context.database.unit_of_work() as session:
        await resumes.wait_to_read_resume(session, claimed, ReadingWait(stated_seconds=3600))


@pytest.mark.parametrize("setback", [put_back, wait_an_hour])
async def test_a_reading_that_will_be_tried_again_is_shown_as_waiting(
    app: RunningApp, setback: Callable[[ResumeClaim, RunningApp], Awaitable[None]]
) -> None:
    async with app.signed_in_client() as (client, token):
        await send_file(client, token)
        await setback(await claim(app), app)
        page = shown((await client.get(PATH)).text)

    assert STATE_SENTENCES[ResumeState.WAITING] in page
    assert "could not read it" not in page


@pytest.mark.parametrize("failure", RESUME_FAILURES)
async def test_a_failed_reading_says_why_and_what_to_do(
    app: RunningApp, failure: ResumeFailure
) -> None:
    async with app.signed_in_client() as (client, token):
        await send_file(client, token)
        claimed = await claim(app)
        async with app.context.database.unit_of_work() as session:
            await resumes.fail_resume_reading(session, claimed, failure)
        page = shown((await client.get(PATH)).text)

    assert f"could not read it. {failure_sentence(failure)}" in page


async def test_a_change_needs_the_csrf_token(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, _):
        upload = await send_file(client, "wrong")
        remove = await client.post(f"{PATH}/remove", data={"csrf_token": "wrong"})
        skip = await client.post(f"{PATH}/skip", data={"csrf_token": "wrong"})

    assert [upload.status_code, remove.status_code, skip.status_code] == [403, 403, 403]
    assert await stored(app) is None


async def test_an_upload_from_nobody_or_elsewhere_is_refused_before_its_body(
    app: RunningApp,
) -> None:
    nobody = await answer_before_the_end(app, httpx2.Cookies(), "token", HTMX)
    async with app.signed_in_client() as (client, token):
        elsewhere = await answer_before_the_end(
            app, client.cookies, token, {"Origin": "http://elsewhere.example"}
        )

    assert (nobody.status, nobody.headers["hx-redirect"]) == (401, "/login")
    assert elsewhere.status == 403
    assert await stored(app) is None


def watch_counting(monkeypatch: pytest.MonkeyPatch, app: RunningApp) -> asyncio.Event:
    counted = asyncio.Event()
    count = app.context.attempt_limits.count_resume_reading

    async def count_and_tell(account_id: UUID) -> None:
        await count(account_id)
        counted.set()

    monkeypatch.setattr(app.context.attempt_limits, "count_resume_reading", count_and_tell)
    return counted


@pytest.mark.parametrize("ending", ["signs out", "is deleted"])
async def test_an_account_gone_while_the_file_arrives_stores_nothing(
    app: RunningApp, database: Database, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    release = asyncio.Event()
    counted = watch_counting(monkeypatch, app)
    account_id = await account_of(app)
    async with app.signed_in_client() as (client, token):
        sending = asyncio.create_task(send_slowly(client, token, release, headers=HTMX))
        async with asyncio.timeout(10):
            await counted.wait()
        assert "Checked out connections: 0" in app.context.database.engine.pool.status()
        if ending == "signs out":
            await client.post("/logout", data={"csrf_token": token})
        else:
            await delete_account(database, account_id)
        release.set()
        response = await sending

    assert response.status_code == 401
    assert response.headers["HX-Redirect"].startswith("/login")
    async with database.unit_of_work() as session:
        assert await resumes.find_resume_summary(session, account_id) is None


async def test_an_account_deleted_while_the_file_is_stored_is_asked_to_sign_in(
    app: RunningApp, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    account_id = await account_of(app)

    async def delete_then_keep(
        owner: UUID, name: str, content: bytes, *, database: Database
    ) -> ResumeSummary:
        await delete_account(database, owner)
        return await keep_resume(owner, name, content, database=database)

    monkeypatch.setattr(resume, "keep_resume", delete_then_keep)
    async with app.signed_in_client() as (client, token):
        response = await send_file(client, token, headers=HTMX)

    assert response.status_code == 401
    async with database.unit_of_work() as session:
        assert await resumes.find_resume_summary(session, account_id) is None


async def test_a_database_that_is_away_is_said_so(
    app: RunningApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unreachable(*_: object, **__: object) -> None:
        raise exc.OperationalError("INSERT", {}, ConnectionError("away"))

    monkeypatch.setattr(resume, "keep_resume", unreachable)
    async with app.signed_in_client() as (client, token):
        plain = await send_file(client, token)
        control = await send_file(client, token, headers=HTMX)

    assert (plain.status_code, control.status_code) == (503, 503)
    assert "could not reach its database" in plain.text
    assert control.headers["HX-Retarget"] == "#notices"
    assert await stored(app) is None


async def test_uncounted_uploads_are_refused(
    app: RunningApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unreachable(_: UUID) -> None:
        raise AttemptLimitsUnavailableError("ConnectionError")

    monkeypatch.setattr(app.context.attempt_limits, "count_resume_reading", unreachable)
    async with app.signed_in_client() as (client, token):
        response = await send_file(client, token)

    assert_refused(response, refusal_sentence(UploadRefusedError(UploadRefusal.NOT_COUNTED)), 503)
    assert await stored(app) is None


async def test_an_account_may_send_only_so_many_files_refused_ones_included(
    app_settings: Callable[..., Settings], database: Database
) -> None:
    async with running_app(app_settings(resume_upload_max_attempts=3)) as app:
        async with app.signed_in_client() as (client, token):
            await send_file(client, token, b"words")
            await send_file(client, token, sized(LIMIT + MEBIBYTE))
            third = await send_file(client, token)
            fourth = await send_file(client, token, WORD, "b.docx")
        async with app.signed_in_client(OTHER_EMAIL) as (other, other_token):
            another = await send_file(other, other_token)

        assert (third.status_code, another.status_code) == (303, 303)
        assert_refused(
            fourth, "Too many files have been sent or read again. Try again in 60 minutes.", 429
        )
        assert 3500 < int(fourth.headers["Retry-After"]) <= 3600
        kept = await stored(app)
        assert kept is not None
        assert kept.format == "pdf"


async def test_only_so_many_files_are_taken_in_at_once(
    app_settings: Callable[..., Settings],
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with running_app(app_settings(resume_uploads_at_once=1)) as app:
        release = asyncio.Event()
        counted = watch_counting(monkeypatch, app)
        async with app.signed_in_client() as (client, token):
            first = asyncio.create_task(send_slowly(client, token, release))
            async with asyncio.timeout(10):
                await counted.wait()
            second = await send_file(client, token)
            from_the_profile = await client.post(
                Journey.PROFILE.path_of(RESUME),
                content=form_body(token, resume_part()),
                headers={"Content-Type": CONTENT_TYPE},
            )
            release.set()
            finished = await first
            third = await send_file(client, token)

        busy = refusal_sentence(UploadRefusedError(UploadRefusal.BUSY))
        assert_refused(second, busy, 503)
        assert_refused(from_the_profile, busy, 503)
        assert (finished.status_code, third.status_code) == (303, 303)


async def test_a_body_that_arrives_too_slowly_gives_up_its_place(
    app_settings: Callable[..., Settings], database: Database
) -> None:
    settings = app_settings(resume_uploads_at_once=1, resume_upload_receive_seconds=3)
    async with running_app(settings) as app, app.signed_in_client() as (client, token):
        slow = await answer_before_the_end(app, client.cookies, token)
        after = await send_file(client, token)

    assert slow.status == 422
    assert refusal_sentence(UploadRefusedError(UploadRefusal.TOO_SLOW)) in shown(slow.text)
    assert after.status_code == 303


@pytest.mark.parametrize("share", [0.5, 1.0], ids=["dropped half way", "length too large"])
async def test_a_connection_dropped_before_the_end_stores_nothing_and_frees_its_place(
    app_settings: Callable[..., Settings],
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    share: float,
) -> None:
    async with running_app(app_settings(resume_uploads_at_once=1)) as app:
        counted = watch_counting(monkeypatch, app)
        async with app.signed_in_client() as (client, token):
            body = form_body(token, resume_part(sized(MEBIBYTE)))
            _, writer = await raw_upload(
                app, client.cookies, body[: int(len(body) * share)], len(body) + 9
            )
            async with asyncio.timeout(10):
                await counted.wait()
            assert await stored(app) is None
            writer.close()

            async def taken_in() -> bool:
                return (await send_file(client, token, b"words")).status_code == 422

            await eventually(taken_in)

        assert await stored(app) is None


# Starlette leaves the temporary file of a part that never ended to the garbage collector.
LEFT_TO_THE_COLLECTOR = pytest.mark.filterwarnings(
    "ignore::ResourceWarning", "ignore::pytest.PytestUnraisableExceptionWarning"
)


@LEFT_TO_THE_COLLECTOR
async def test_a_body_that_ends_before_its_file_does_stores_nothing(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        whole = form_body(token, resume_part(sized(2 * MEBIBYTE)))
        response = await client.post(
            PATH, content=whole[:MEBIBYTE], headers={"Content-Type": CONTENT_TYPE}
        )

    assert_refused(response, NO_FILE)
    assert await stored(app) is None


@LEFT_TO_THE_COLLECTOR
async def test_a_length_shorter_than_the_body_stores_nothing(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        body = form_body(token, resume_part(sized(MEBIBYTE)))
        reader, writer = await raw_upload(app, client.cookies, body, len(body) // 2)
        async with asyncio.timeout(10):
            status = await reader.readline()
        writer.close()
        with suppress(ConnectionError):
            await writer.wait_closed()

    assert status.split()[1] in (b"400", b"422")
    assert await stored(app) is None


def route_paths(app: RunningApp) -> set[str]:
    contexts = iter_route_contexts(create_app(app.context, lambda: None).routes)
    return {context.path for context in contexts if context.path}


async def test_every_other_path_keeps_the_small_body_limit(app: RunningApp) -> None:
    look_alikes = {"/profile/check/a/b/correct", "/profile/check/a/correct/more"}
    added = {f"/profile/check/add/{kind}" for kind in (*CAREER_KINDS, "jobs")}
    application = APPLICATION_PATH.format(job_id=uuid4())
    paths = route_paths(app) | look_alikes | added | {application}
    paths |= {"/nowhere", f"{PATH}/", "/static/css/app.css"}
    larger = b"x" * (16 * 1024 + 1)
    async with app.signed_in_client() as (client, _):
        refused = {
            path: (await client.post(path, content=larger)).status_code for path in sorted(paths)
        }
        other_method = await client.put(PATH, content=larger)

    changes = {f"{PATH}/remove", f"{PATH}/read-again", PATH}
    assert {"/login", "/signup", "/setup/basics"} | changes <= paths
    assert {path for path, status in refused.items() if status != 413} == {
        *(journey.path_of(step) for journey in Journey for step in (RESUME, JOB_PREFERENCES)),
        CORRECT_PATH,
        *(f"/profile/check/add/{kind}" for kind in ("job", *NAME_BOXES)),
        application,
        applications.CHANGE_PATH,
    }
    assert other_method.status_code == 413


async def test_no_log_line_carries_the_file_name_or_its_content(
    app_settings: Callable[..., Settings],
    database: Database,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    name, content = "Zebulon-Quillfeather.pdf", PDF + b" quillmarker"
    caplog.set_level(logging.DEBUG)
    async with (
        running_app(app_settings(resume_upload_max_attempts=4)) as app,
        app.signed_in_client() as (client, token),
    ):
        await send_file(client, token, content, name)
        await send_file(client, token, b"quillmarker", name)
        await send_parts(client, token, resume_part(content, name * 300))

        async def fail(*_: object, **__: object) -> None:
            raise exc.OperationalError("INSERT", {}, ConnectionError("away"))

        monkeypatch.setattr(resume, "keep_resume", fail)
        await send_file(client, token, content, name)
        await send_file(client, token, content, name)

    logged = caplog.text + "".join(str(record.__dict__) for record in caplog.records)
    assert "Quillfeather" not in logged
    assert "quillmarker" not in logged
