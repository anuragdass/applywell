from uuid import uuid4

import pytest
from pydantic import SecretStr

from applywell.services.secret_storage import (
    NoEncryptionKeyError,
    SecretNotReadableError,
    SecretStorage,
)

FIRST = SecretStr("the first key of this installation, long enough")
SECOND = SecretStr("the key that came after it, also long enough")
SECRET = SecretStr("pässwörd of a mailbox")
ACCOUNT = uuid4()


def test_a_secret_is_read_again_and_does_not_show() -> None:
    storage = SecretStorage([FIRST])

    sealed = storage.seal(SECRET, "mailbox", ACCOUNT)

    assert storage.open(sealed, "mailbox", ACCOUNT) == SECRET
    assert SECRET.get_secret_value().encode() not in sealed
    assert FIRST.get_secret_value() not in repr(storage)


def test_the_same_secret_never_looks_the_same_twice() -> None:
    storage = SecretStorage([FIRST])

    assert len({storage.seal(SECRET, "mailbox", ACCOUNT) for _ in range(5)}) == 5


def test_a_secret_copied_to_another_account_cannot_be_read() -> None:
    storage = SecretStorage([FIRST])
    sealed = storage.seal(SECRET, "mailbox", ACCOUNT)

    with pytest.raises(SecretNotReadableError):
        storage.open(sealed, "mailbox", uuid4())


def test_a_changed_or_shortened_secret_cannot_be_read() -> None:
    storage = SecretStorage([FIRST])
    sealed = storage.seal(SECRET, "mailbox", ACCOUNT)
    changed = [
        sealed[:place] + bytes([sealed[place] ^ 1]) + sealed[place + 1 :]
        for place in range(len(sealed))
    ]
    shortened = [sealed[:length] for length in range(len(sealed))]

    for damaged in changed + shortened:
        with pytest.raises(SecretNotReadableError):
            storage.open(damaged, "mailbox", ACCOUNT)


def test_after_a_key_change_the_old_key_only_reads() -> None:
    before = SecretStorage([FIRST]).seal(SECRET, "mailbox", ACCOUNT)
    changed = SecretStorage([SECOND, FIRST])

    after = changed.seal(SECRET, "mailbox", ACCOUNT)

    assert changed.open(before, "mailbox", ACCOUNT) == SECRET
    assert SecretStorage([SECOND]).open(after, "mailbox", ACCOUNT) == SECRET
    with pytest.raises(SecretNotReadableError):
        SecretStorage([SECOND]).open(before, "mailbox", ACCOUNT)


def test_without_a_key_nothing_is_kept() -> None:
    storage = SecretStorage([])

    assert not storage.is_available
    with pytest.raises(NoEncryptionKeyError):
        storage.seal(SECRET, "mailbox", ACCOUNT)
