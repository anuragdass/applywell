"""Connects to servers that a person names, and never to one inside the network of the app."""

import asyncio
import socket
from collections.abc import Callable
from ipaddress import IPv4Address, IPv6Address, IPv6Network, ip_address
from typing import Final

type Address = IPv4Address | IPv6Address
type MayReach = Callable[[Address], bool]

# Leads to any IPv4 address, also a private one, where the network translates between the two.
_TRANSLATED: Final = IPv6Network("64:ff9b::/96")


class UnknownServerError(Exception):
    pass


class PrivateServerError(Exception):
    pass


def is_public(address: Address) -> bool:
    if address.is_multicast or not address.is_global:
        return False
    return isinstance(address, IPv4Address) or not (
        address in _TRANSLATED or address.ipv4_mapped or address.sixtofour or address.teredo
    )


async def connect_to(host: str, port: int, may_reach: MayReach) -> socket.socket:
    """To the very address that was checked: a name can lead elsewhere a moment later."""
    loop = asyncio.get_running_loop()
    try:
        found = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as error:
        raise UnknownServerError from error
    allowed = [one for one in found if may_reach(ip_address(one[4][0]))]
    if not allowed:
        raise PrivateServerError
    failures: list[OSError] = []
    for family, kind, protocol, _, address in allowed:
        connection = socket.socket(family, kind, protocol)
        connection.setblocking(False)
        try:
            await loop.sock_connect(connection, address)
        except OSError as error:
            connection.close()
            failures.append(error)
        except BaseException:
            connection.close()
            raise
        else:
            return connection
    raise failures[-1]
