from collections.abc import Mapping
from uuid import uuid4

import httpx2
import pytest
from playwright.async_api import Browser, expect

from applywell.schemas.applications import WantedJob
from applywell.schemas.recruiter_contact import RecruiterContact
from applywell.services.applications import forget_applied_by_hand
from tests.graphs.test_application import ai
from tests.services.emailing import ADDRESS, MEERA, Mailing, mailing
from tests.services.test_email_preparation import LookupService, with_lookup
from tests.web.conftest import RunningApp, after_the_quiet_moment
from tests.web.markup import element, elements
from tests.web.test_applications import job, path, save, want
from tests.web.test_applications_browser import SMALL_TARGETS
from tests.web.test_check_browser import open_signed_in, tab_to
from tests.web.test_fields_browser import SIDEWAYS

__all__ = ["ai", "job", "mailing"]

LIST = "/applications/emails"
MAILBOX = "/settings/mailbox"
POSTED = RecruiterContact(
    address="jobs@orchard.example", source="post", shown="Send your resume to jobs@orchard.example"
)
LISTED = RecruiterContact(
    address="hr@orchard.example", source="lookup", page="https://orchard.example/team"
)


def email(job: WantedJob) -> str:
    return f"{path(job)}/email"


def draft(page: str) -> dict[str, str]:
    """What the form sends when the person changes nothing."""
    form = page[page.index('id="email-form"') :]
    seen = next(one for one in elements(form) if one.attributes.get("name") == "seen")
    body = form[form.index("<textarea") :]
    return {
        "seen": seen.attributes["value"] or "",
        "subject": element(page, "subject").attributes["value"] or "",
        "body": body[body.index(">") + 1 : body.index("</textarea>")].strip(),
    }


def shown(page: str) -> Mapping[str, str]:
    """What the page sends along when it asks for news."""
    after = page[page.index('id="email-shown"') :]
    fields = [item.attributes for item in elements(after[: after.index("</div>")])]
    return {field["name"] or "": field["value"] or "" for field in fields if "name" in field}


async def step(
    client: httpx2.AsyncClient, token: str, job: WantedJob, action: str
) -> httpx2.Response:
    return await save(client, token, f"{email(job)}/step", action=action)


async def test_an_email_is_asked_for_read_changed_and_sent(
    app: RunningApp, mailing: Mailing
) -> None:
    where = email(mailing.job)
    async with app.signed_in_client() as (client, token):
        application = (await client.get(path(mailing.job))).text
        before = (await client.get(where)).text
        asked = await step(client, token, mailing.job, "write")
        waiting = (await client.get(asked.headers["location"])).text
        await mailing.prepare(await mailing.claim_to_prepare())
        no_address = (await client.get(where)).text
        named = await save(
            client, token, f"{where}/address", address=MEERA.address, first_name="Meera"
        )
        await mailing.prepare(await mailing.claim_to_prepare())
        written = (await client.get(named.headers["location"])).text
        words = draft(written) | {"body": "Hello Meera,\r\n\r\nI like trees.\r\n"}
        approved = await save(client, token, where, **words)
        leaving = (await client.get(approved.headers["location"])).text
        await mailing.send()
        sent = (await client.get(where)).text

    assert f'href="{where}"' in application
    assert "Write an email" in before
    assert "Your email is being written" in waiting
    assert "No address found" in no_address
    assert "Hello Meera," in written
    assert ADDRESS in written
    assert "You entered this address" in written
    assert "Do not send it yet" in leaving
    assert "This email was sent on" in sent
    assert "I like trees." in sent
    [message] = mailing.postbox.taken
    assert message.recipient == MEERA.address
    assert message.text.startswith("Hello Meera,\n\nI like trees.\n\n")


async def test_a_search_that_failed_is_not_shown_as_nobody_found(
    app: RunningApp, mailing: Mailing
) -> None:
    with_lookup(mailing, LookupService(status=401))
    await mailing.write(contact=None)
    async with app.signed_in_client() as (client, _):
        searched = (await client.get(email(mailing.job))).text

    assert "The search for an address did not work" in searched
    assert "it is not known whether there is one" in searched
    assert "No address found" not in searched
    assert f'action="{email(mailing.job)}/address"' in searched
    assert "Try again" in searched


async def test_the_page_says_where_an_address_was_found(app: RunningApp, mailing: Mailing) -> None:
    async with app.signed_in_client() as (client, _):
        await mailing.write(contact=POSTED)
        posted = (await client.get(email(mailing.job))).text
        await mailing.write(contact=LISTED)
        listed = (await client.get(email(mailing.job))).text

    assert "The address is in the job post" in posted
    assert POSTED.shown in posted
    assert "The address is on a public web page" in listed
    assert 'href="https://orchard.example/team"' in listed


@pytest.mark.parametrize(
    ("typed", "said"),
    [
        ({"subject": " "}, "Enter a subject."),
        ({"subject": "x" * 401}, "Use at most 400 characters."),
        ({"body": ""}, "Write a few words."),
        ({"body": "x" * 5001}, "Use at most 5000 characters."),
        ({"subject": "One\nBcc: other@example.com"}, "a character that cannot be sent"),
        ({"body": "One\x07"}, "a character that cannot be sent"),
    ],
)
async def test_a_text_that_cannot_be_sent_is_kept_and_named(
    app: RunningApp, mailing: Mailing, typed: dict[str, str], said: str
) -> None:
    await mailing.write()
    async with app.signed_in_client() as (client, token):
        words = draft((await client.get(email(mailing.job))).text) | {"body": "My own words"}
        refused = await save(client, token, email(mailing.job), **words | typed)

    assert refused.status_code == 422
    assert said in refused.text
    assert ("My own words" in refused.text) == ("body" not in typed)
    assert await mailing.state() == ("to_check", None)


async def test_the_longest_text_in_any_script_is_taken(app: RunningApp, mailing: Mailing) -> None:
    await mailing.write()
    async with app.signed_in_client() as (client, token):
        words = draft((await client.get(email(mailing.job))).text) | {"body": "\U00020000" * 5000}
        approved = await save(client, token, email(mailing.job), **words)

    assert approved.status_code == 303
    assert await mailing.state() == ("approved", None)


async def test_an_email_whose_recipient_changed_is_not_sent_and_keeps_the_words(
    app: RunningApp, mailing: Mailing
) -> None:
    await mailing.write()
    async with app.signed_in_client() as (client, token):
        words = draft((await client.get(email(mailing.job))).text) | {"body": "My own words"}
        await mailing.write(contact=POSTED)
        refused = await save(client, token, email(mailing.job), **words)
        again = await save(client, token, email(mailing.job), **draft(refused.text))

    assert refused.status_code == 422
    assert "something else about it has changed" in refused.text
    assert "the recipient, your name, your mailbox or your resume" in refused.text
    assert draft(refused.text)["body"] == "My own words"
    assert POSTED.address in refused.text
    assert again.status_code == 303
    assert await mailing.state() == ("approved", None)


@pytest.mark.parametrize("address", ["", "meera", "meera@orchard.example, other@example.com"])
async def test_only_one_whole_address_is_taken(
    app: RunningApp, mailing: Mailing, address: str
) -> None:
    async with app.signed_in_client() as (client, token):
        refused = await save(client, token, f"{email(mailing.job)}/address", address=address)
        page = (await client.get(email(mailing.job))).text

    assert refused.status_code == 422
    assert "Enter a full email address" in refused.text
    assert "No email yet" in page


async def test_an_approved_email_can_be_taken_back_and_then_left_out(
    app: RunningApp, mailing: Mailing
) -> None:
    await mailing.write()
    await mailing.approve()
    async with app.signed_in_client() as (client, token):
        back = await step(client, token, mailing.job, "take_back")
        open_again = (await client.get(back.headers["location"])).text
        await step(client, token, mailing.job, "decline")
        left_out = (await client.get(email(mailing.job))).text
        late = await save(client, token, email(mailing.job), **draft(open_again))
        said = (await client.get(late.headers["location"])).text

    assert "This email is not sent until you say so." in open_again
    assert "Send this email" in open_again
    assert "Write one after all" in left_out
    assert "Send this email" not in left_out
    assert "Nothing was done, because this email has changed." in said
    assert await mailing.state() == ("not_wanted", None)


async def test_the_person_says_what_became_of_an_unclear_sending(
    app: RunningApp, mailing: Mailing
) -> None:
    await mailing.write()
    await mailing.approve()
    mailing.postbox.outcome = "unconfirmed"
    await mailing.send()
    async with app.signed_in_client() as (client, token):
        unclear = (await client.get(email(mailing.job))).text
        listed = [(await client.get(one)).text for one in ("/applications", "/")]
        said = await step(client, token, mailing.job, "not_left")
        after = (await client.get(said.headers["location"])).text

    assert "Check whether it was sent" in unclear
    for one, sentence in zip(
        listed, ("An email to a recruiter waits for you.", "An email needs a look"), strict=True
    ):
        assert sentence in one
    assert "Saved: this email was not sent." in after
    assert "Send this email" in after


async def test_an_address_that_takes_no_emails_leads_to_another_one(
    app: RunningApp, mailing: Mailing
) -> None:
    await mailing.write()
    await mailing.approve()
    mailing.postbox.outcome = "address_refused"
    await mailing.send()
    async with app.signed_in_client() as (client, _):
        page = (await client.get(email(mailing.job))).text

    assert "This email was not sent" in page
    assert "this address takes no emails" in page
    assert "Write to another address" in page


async def test_without_a_mailbox_the_pages_lead_to_it(app: RunningApp, mailing: Mailing) -> None:
    await mailing.write()
    await mailing.disconnect()
    async with app.signed_in_client() as (client, token):
        page = (await client.get(email(mailing.job))).text
        listed = (await client.get(LIST)).text
        refused = await step(client, token, mailing.job, "write")

    for one in (page, listed):
        assert "Your mailbox is not connected" in one
        assert f'href="{MAILBOX}"' in one
    assert "Send this email" not in page
    assert refused.headers["location"].endswith("?said=changed")


async def test_an_application_that_was_taken_back_has_no_email(
    app: RunningApp, mailing: Mailing
) -> None:
    await mailing.write()
    assert await forget_applied_by_hand(mailing.job, database=mailing.database)
    async with app.signed_in_client() as (client, token):
        page = await client.get(email(mailing.job))
        news = await client.get(
            f"{email(mailing.job)}/news", params={"seen": ""}, headers={"HX-Request": "true"}
        )
        sent = await save(client, token, email(mailing.job), subject="Hello", body="Hello")
        application = (await client.get(path(mailing.job))).text
        listed = (await client.get(LIST)).text

    for one in (page, sent):
        assert (one.status_code, one.headers["location"]) == (303, path(mailing.job))
    assert (news.status_code, news.headers["HX-Redirect"]) == (204, path(mailing.job))
    assert "Email the recruiter" not in application
    assert "No emails yet" in listed


async def test_nobody_else_sees_or_sends_an_email(app: RunningApp, mailing: Mailing) -> None:
    await mailing.write()
    await app.complete_setup("other@example.com")
    async with app.signed_in_client("other@example.com") as (client, token):
        page = await client.get(email(mailing.job))
        sent = await save(client, token, email(mailing.job), subject="Hello", body="Hello")
        decided = await step(client, token, mailing.job, "decline")
        listed = (await client.get(LIST)).text
        unknown = await client.get(f"/applications/{uuid4()}/email")
        forged = await client.post(email(mailing.job))

    assert (page.status_code, sent.status_code, unknown.status_code) == (404, 404, 404)
    assert forged.status_code == 403
    assert decided.status_code in (303, 404)
    assert MEERA.address not in listed
    assert await mailing.state() == ("to_check", None)


async def test_the_list_puts_what_waits_first(app: RunningApp, mailing: Mailing) -> None:
    other = await want(app, mailing.database, "Forester")
    await mailing.apply_to(other)
    await mailing.write()
    await mailing.approve()
    await mailing.send()
    await mailing.write(other)
    async with app.signed_in_client() as (client, _):
        listed = (await client.get(LIST)).text
        second = (await client.get(email(other))).text

    assert listed.index("Waiting for you") < listed.index("Forester")
    assert listed.index("Forester") < listed.index(">Sent<") < listed.index("Gardener")
    assert "You have written to this address before" in second


async def test_the_switch_decides_whether_new_emails_wait(
    app: RunningApp, mailing: Mailing
) -> None:
    where = f"{MAILBOX}/sending"
    async with app.signed_in_client() as (client, token):
        unsure = await save(client, token, where, automatic="true")
        turned_on = await save(client, token, where, automatic="true", understood="yes")
        on = (await client.get(turned_on.headers["location"])).text
        await mailing.write()
        automatic = await mailing.state()
        leaving = (await client.get(email(mailing.job))).text
        turned_off = await save(client, token, where, automatic="false")
        off = (await client.get(turned_off.headers["location"])).text

    assert unsure.status_code == 422
    assert "Tick this box if emails may be sent" in unsure.text
    assert "New emails to recruiters are now sent without asking you." in on
    assert automatic == ("approved", None)
    assert "You let emails to recruiters go out without asking" in leaving
    assert "You are asked before an email is sent" in off
    assert await mailing.state() == ("to_check", None)


async def test_without_a_mailbox_there_is_nothing_to_switch(
    app: RunningApp, mailing: Mailing
) -> None:
    await mailing.disconnect()
    async with app.signed_in_client() as (client, token):
        done = await save(client, token, f"{MAILBOX}/sending", automatic="true", understood="yes")
        page = (await client.get(MAILBOX)).text

    assert done.headers["location"] == MAILBOX
    assert "Send without asking" not in page


async def test_news_leaves_a_text_alone_that_someone_is_changing(
    app: RunningApp, mailing: Mailing
) -> None:
    news = f"{email(mailing.job)}/news"
    await mailing.ask()
    async with app.signed_in_client() as (client, _):
        waiting = (await client.get(email(mailing.job))).text
        same = await client.get(news, params=shown(waiting))
        await mailing.prepare(await mailing.claim_to_prepare())
        written = await client.get(news, params=shown(waiting))
        typing = shown(written.text)
        await mailing.write(contact=POSTED)
        told = await client.get(news, params=typing)

    assert same.status_code == 204
    assert written.headers["hx-retarget"] == "#email-body"
    assert typing["typing"] == "true"
    assert "hx-retarget" not in told.headers
    assert "This page has changed since you opened it." in told.text


async def test_an_email_appears_on_the_open_page_and_is_sent_by_keyboard(
    chromium: Browser, app: RunningApp, mailing: Mailing
) -> None:
    await mailing.ask()
    page = await open_signed_in(chromium, app, path(mailing.job))
    await tab_to(page, page.get_by_role("link", name="Email the recruiter"))
    await page.keyboard.press("Enter")
    await expect(page.get_by_text("Your email is being written")).to_be_visible()

    await mailing.prepare(await mailing.claim_to_prepare())

    await expect(page.get_by_role("heading", name="Read it before it is sent")).to_be_visible()
    for width in (320, 768, 1440):
        await page.set_viewport_size({"width": width, "height": 800})
        for size in ("100%", "200%"):
            await page.evaluate("size => document.documentElement.style.fontSize = size", size)
            assert await page.evaluate(SIDEWAYS) == 0, (width, size)
            assert await page.evaluate(SMALL_TARGETS) == [], (width, size)
    await after_the_quiet_moment(page)
    await tab_to(page, page.get_by_role("button", name="Send this email"))
    await page.keyboard.press("Enter")
    await expect(page.get_by_text("You approved this email")).to_be_visible()
    await mailing.send()
    await expect(page.get_by_text("This email was sent on")).to_be_visible()
    await page.close()
