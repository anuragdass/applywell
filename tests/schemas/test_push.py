import pytest
from pydantic import ValidationError

from applywell.schemas.push import (
    PushMessage,
    PushSubscription,
    base64url_text,
    new_vapid_private_key,
    vapid_keys,
)
from tests.push_service import Browser


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://fcm.googleapis.com/fcm/send/abc:APA91b-_x",
        "https://fcm.googleapis.com/wp/abc",
        "https://jmt17.google.com/fcm/send/abc",
        "https://updates.push.services.mozilla.com/wpush/v2/gAAAA",
        "https://web.push.apple.com/QGdfsd",
        "https://wns2-db5p.notify.windows.com/w/?token=BQYA%3d",
    ],
)
def test_the_known_push_services_are_taken(endpoint: str) -> None:
    subscription = Browser(endpoint=endpoint).subscription

    assert subscription.endpoint == endpoint
    assert endpoint not in repr(subscription)


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://fcm.googleapis.com/fcm/send/a",
        "https://FCM.googleapis.com/fcm/send/a",
        "HTTPS://fcm.googleapis.com/fcm/send/a",
        "https://fcm.googleapis.com./fcm/send/a",
        "https://fcm.googleapis.com:443/fcm/send/a",
        "https://fcm.googleapis.com:8443/fcm/send/a",
        "https://user@fcm.googleapis.com/fcm/send/a",
        "https://fcm.googleapis.com@127.0.0.1/a",
        "https://127.0.0.1/fcm.googleapis.com/a",
        "https://127.0.0.1\\@fcm.googleapis.com/a",
        "https://fcm.googleapis.com\\@127.0.0.1/a",
        "https://[::1]/a",
        "https://2130706433/a",
        "https://0x7f.1/a",
        "https://fcm.googleapis.com.example.net/a",
        "https://evilfcm.googleapis.com/a",
        "https://fcm-googleapis.com/a",
        "https://fcm.googleapis.co/a",
        "https://mail.google.com/a",
        "https://googleapis.com/a",
        "https://evilpush.apple.com/a",
        "https://push.apple.com/a",
        "https://notify.windows.com.example.net/a",
        "https://evilpush.services.mozilla.com/a",
        "https://fcm.googleapis.com",
        "https://fcm.googleapis.com?a",
        "https://fcm.googleapis.com#@127.0.0.1/a",
        "https://fcm.googleapis%2ecom/a",
        "https://\uff46cm.googleapis.com/a",
        " https://fcm.googleapis.com/a",
        "https://fcm.googleapis.com/a\n",
        "https://fcm.googleapis.com/" + "a" * 2048,
        "",
    ],
)
def test_any_other_address_is_refused_without_repeating_it(endpoint: str) -> None:
    browser = Browser().subscription

    with pytest.raises(ValidationError, match="known push service") as raised:
        PushSubscription(endpoint=endpoint, p256dh=browser.p256dh, auth=browser.auth)

    assert "input_value" not in str(raised.value)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("p256dh", ""),
        ("p256dh", "not base64!"),
        ("p256dh", base64url_text(b"\x04" + b"\x01" * 64)),
        ("p256dh", base64url_text(b"\x04" * 33)),
        ("auth", base64url_text(b"a" * 15)),
        ("auth", "a"),
    ],
)
def test_unusable_browser_keys_are_refused(name: str, value: str) -> None:
    values = Browser().subscription.model_dump() | {name: value}

    with pytest.raises(ValidationError):
        PushSubscription.model_validate(values)


@pytest.mark.parametrize(
    "path", ["//evil.example", "https://evil.example", "settings", "/\\evil.example", ""]
)
def test_a_message_only_opens_a_path_of_the_app(path: str) -> None:
    with pytest.raises(ValidationError):
        PushMessage(title="t", body="b", topic="test", path=path)


def test_a_new_private_key_is_usable_and_new_each_time() -> None:
    first, second = new_vapid_private_key(), new_vapid_private_key()

    assert first != second
    assert vapid_keys(first).server_key == vapid_keys(first).server_key
    assert first not in repr(vapid_keys(first))


@pytest.mark.parametrize("value", ["", "short", "A" * 43, "_" * 43, "a key"])
def test_an_unusable_private_key_is_refused(value: str) -> None:
    with pytest.raises(ValueError, match=r"."):
        vapid_keys(value)
