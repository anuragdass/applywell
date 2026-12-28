import asyncio
import socket
from ipaddress import ip_address

import pytest

from applywell.clients.public_address import (
    Address,
    PrivateServerError,
    UnknownServerError,
    connect_to,
    is_public,
)

LOOPBACK = "127.0.0.1"

type Found = tuple[socket.AddressFamily, socket.SocketKind, int, str, tuple[str, int]]


def is_loopback(address: Address) -> bool:
    return address.is_loopback


def lead_to(monkeypatch: pytest.MonkeyPatch, *addresses: str) -> None:
    async def getaddrinfo(host: str, port: int, *, type: socket.SocketKind) -> list[Found]:
        return [(socket.AF_INET, type, 0, "", (address, port)) for address in addresses]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", getaddrinfo)


@pytest.mark.parametrize("address", ["8.8.8.8", "142.250.4.108", "2607:f8b0:400e:c00::6c"])
def test_an_address_of_the_internet_is_public(address: str) -> None:
    assert is_public(ip_address(address))


@pytest.mark.parametrize(
    "address",
    [
        "10.0.0.5",
        "172.17.0.2",
        "192.168.1.1",
        "127.0.0.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",  # noqa: S104
        "224.0.0.1",
        "255.255.255.255",
        "::1",
        "::",
        "fe80::1",
        "fd00::1",
        "ff0e::1",
        "::ffff:10.0.0.5",
        "::ffff:8.8.8.8",
        "2002:0a00:0005::1",
        "2001:0:4136:e378:8000:63bf:3fff:fdd2",
        "64:ff9b::a00:5",
    ],
)
def test_any_way_into_a_private_network_is_not_public(address: str) -> None:
    assert not is_public(ip_address(address))


async def test_a_name_that_leads_into_the_private_network_is_never_connected_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with socket.create_server((LOOPBACK, 0)) as inside:
        inside.setblocking(False)
        lead_to(monkeypatch, LOOPBACK, "10.0.0.5")

        with pytest.raises(PrivateServerError):
            await connect_to("mail.example.com", inside.getsockname()[1], is_public)

        with pytest.raises(BlockingIOError):
            inside.accept()


async def test_only_an_address_that_may_be_reached_is_tried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with socket.create_server((LOOPBACK, 0)) as server:
        lead_to(monkeypatch, "10.0.0.5", LOOPBACK)

        with await connect_to("mail.example.com", server.getsockname()[1], is_loopback) as opened:
            assert opened.getpeername() == server.getsockname()


async def test_the_next_address_is_tried_when_one_does_not_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with socket.create_server((LOOPBACK, 0)) as server:
        lead_to(monkeypatch, "127.0.0.2", LOOPBACK)

        with await connect_to("mail.example.com", server.getsockname()[1], is_loopback) as opened:
            assert opened.getpeername() == server.getsockname()


async def test_a_server_that_refuses_is_said_as_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    with socket.socket() as unused:
        unused.bind((LOOPBACK, 0))
        lead_to(monkeypatch, LOOPBACK)

        with pytest.raises(ConnectionRefusedError):
            await connect_to("mail.example.com", unused.getsockname()[1], is_loopback)


async def test_a_name_nobody_has_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    async def getaddrinfo(*_: object, **__: object) -> list[Found]:
        raise socket.gaierror(socket.EAI_NONAME, "not known")

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", getaddrinfo)

    with pytest.raises(UnknownServerError):
        await connect_to("nobody.example.com", 465, is_public)


async def test_stopping_while_connecting_leaves_no_socket_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened: list[socket.socket] = []
    waiting = asyncio.Event()

    async def never(connection: socket.socket, _: object) -> None:
        opened.append(connection)
        waiting.set()
        await asyncio.Event().wait()

    lead_to(monkeypatch, LOOPBACK)
    monkeypatch.setattr(asyncio.get_running_loop(), "sock_connect", never)
    connecting = asyncio.create_task(connect_to("mail.example.com", 465, is_loopback))
    await asyncio.wait_for(waiting.wait(), 5)
    connecting.cancel()

    with pytest.raises(asyncio.CancelledError):
        await connecting
    assert [connection.fileno() for connection in opened] == [-1]
