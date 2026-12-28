import pytest
from pydantic import ValidationError

from applywell.schemas.connected_mailbox import MailServer


@pytest.mark.parametrize(
    ("typed", "kept"),
    [
        ("smtp.example.com", "smtp.example.com"),
        (" SMTP.Example.com. ", "smtp.example.com"),
        ("mail.xn--bcher-kva.example", "mail.xn--bcher-kva.example"),
    ],
)
def test_the_name_of_a_server_is_taken(typed: str, kept: str) -> None:
    assert MailServer(host=typed, port=465).host == kept


@pytest.mark.parametrize(
    "typed",
    [
        "",
        "localhost",
        "db",
        "10.0.0.5",
        "127.1",
        "0x7f.0x1",
        "[::1]",
        "::1",
        "smtp.example.com:465",
        "https://smtp.example.com",
        "user@smtp.example.com",
        "smtp..example.com",
        "-smtp.example.com",
        "smtp.example.com\r\nQUIT",
        f"{'a.' * 127}com",
    ],
)
def test_anything_but_a_full_name_is_refused(typed: str) -> None:
    with pytest.raises(ValidationError):
        MailServer(host=typed, port=465)
