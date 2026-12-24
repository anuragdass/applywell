import pytest
from pydantic import ValidationError

from applywell.schemas.mail import OutgoingMessage, parse_mailbox

VALID = {"recipient": "person@example.com", "subject": "Subject", "text": "Body"}


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("recipient", "person@example.com\r\nBcc: other@example.com"),
        ("recipient", "person@example.com\n"),
        ("recipient", "Person <person@example.com>"),
        ("recipient", "a@example.com, b@example.com"),
        ("recipient", "not-an-address"),
        ("recipient", "a\udcff@example.com"),
        ("recipient", ""),
        ("subject", "Hello\r\nBcc: other@example.com"),
        ("subject", "Hello\nworld"),
        ("subject", "Hello\u2028world"),
        ("subject", "Hello\x00"),
        ("subject", ""),
        ("text", ""),
        ("html", ""),
    ],
)
def test_an_unsafe_value_is_refused_without_being_echoed(name: str, value: str) -> None:
    with pytest.raises(ValidationError) as raised:
        OutgoingMessage.model_validate(VALID | {name: value})

    assert not value or value not in str(raised.value)
    assert "other@example.com" not in str(raised.value)


def test_a_message_shows_nothing_private_in_repr() -> None:
    message = OutgoingMessage(
        recipient="person@example.com", subject="Private", text="Secret", html="<p>Hidden</p>"
    )

    for text in (repr(message), str(message)):
        for secret in ("person", "Private", "Secret", "Hidden"):
            assert secret not in text


def test_an_international_domain_is_sent_in_its_ascii_form() -> None:
    message = OutgoingMessage.model_validate(VALID | {"recipient": "a@Bücher.Example.com"})

    assert message.recipient == "a@xn--bcher-kva.example.com"


@pytest.mark.parametrize(
    ("raw", "display_name", "address", "domain"),
    [
        ("jobs@example.com", "", "jobs@example.com", "example.com"),
        ("Applywell <jobs@example.com>", "Applywell", "jobs@example.com", "example.com"),
        ('"Jobs, Inc." <jobs@example.com>', "Jobs, Inc.", "jobs@example.com", "example.com"),
        (
            "Büro <josé@bücher.example.com>",
            "Büro",
            "josé@bücher.example.com",
            "xn--bcher-kva.example.com",
        ),
    ],
)
def test_a_sender_is_read_with_its_name(
    raw: str, display_name: str, address: str, domain: str
) -> None:
    mailbox = parse_mailbox(raw)

    assert (mailbox.display_name, mailbox.address, mailbox.domain) == (
        display_name,
        address,
        domain,
    )


@pytest.mark.parametrize(
    "raw",
    [
        "Applywell",
        "a@example.com, b@example.com",
        "Jobs, Inc. <jobs@example.com>",
        "Applywell <jobs@example.com> more",
        "Applywell\r\nBcc: x@example.com <jobs@example.com>",
        "jobs@example.com\n",
        "jobs@localhost",
    ],
)
def test_a_sender_that_is_not_one_address_is_refused(raw: str) -> None:
    with pytest.raises(ValueError):  # noqa: PT011
        parse_mailbox(raw)
