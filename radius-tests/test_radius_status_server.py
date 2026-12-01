"""Status-Server health checks (RFC 5997, HA epic #153).

The `status` virtual server (radius/sites/status) answers Status-Server on
RADIUS_STATUS_PORT with node statistics, but only for the monitoring source
network (RADIUS_STATUS_CLIENT_NETWORK) and secret (RADIUS_STATUS_SECRET).
Packets from any other source get no reply.

Packets are built by hand: Status-Server must carry Message-Authenticator and
the statistics are FreeRADIUS vendor attributes the test dictionary lacks.

Run from the radius container's network namespace (`--network
container:<radius>`) so requests come from 127.0.0.1, the default monitoring
network.
"""

import hashlib
import hmac
import os
import socket
import struct

import pytest

from conftest import RADIUS_HOST

pytestmark = pytest.mark.radius

STATUS_PORT = int(os.getenv("RADIUS_STATUS_PORT", "18121"))
STATUS_SECRET = os.getenv("RADIUS_STATUS_SECRET", "status-test-secret").encode()

STATUS_SERVER = 12
ACCESS_ACCEPT = 2

ATTR_VENDOR_SPECIFIC = 26
ATTR_MESSAGE_AUTHENTICATOR = 80
VENDOR_FREERADIUS = 11344
FR_STATISTICS_TYPE = 127
FR_TOTAL_ACCESS_REQUESTS = 128
STATISTICS_ALL = 0x1F

ZERO_MA = b"\x00" * 16


def _attr(attr_type: int, value: bytes) -> bytes:
    return struct.pack("!BB", attr_type, len(value) + 2) + value


def _freeradius_vsa(attr_type: int, value: bytes) -> bytes:
    return _attr(
        ATTR_VENDOR_SPECIFIC,
        struct.pack("!I", VENDOR_FREERADIUS) + _attr(attr_type, value),
    )


def _status_request(secret: bytes):
    """Return (packet_id, request_authenticator, raw) for a signed Status-Server."""
    packet_id = os.urandom(1)[0]
    authenticator = os.urandom(16)
    attrs = _freeradius_vsa(FR_STATISTICS_TYPE, struct.pack("!I", STATISTICS_ALL))
    attrs += _attr(ATTR_MESSAGE_AUTHENTICATOR, ZERO_MA)
    raw = struct.pack("!BBH", STATUS_SERVER, packet_id, 20 + len(attrs))
    raw += authenticator + attrs
    raw = raw[:-16] + hmac.new(secret, raw, hashlib.md5).digest()
    return packet_id, authenticator, raw


def _send(raw: bytes, dest: str, source: str | None = None, timeout: float = 3):
    """Send one packet; return the reply bytes, or None on timeout."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        if source:
            sock.bind((source, 0))
        sock.settimeout(timeout)
        sock.sendto(raw, (dest, STATUS_PORT))
        try:
            reply, _ = sock.recvfrom(4096)
        except socket.timeout:
            return None
    return reply


def _freeradius_attrs(reply: bytes) -> dict[int, bytes]:
    """FreeRADIUS vendor attributes of a reply, keyed by attribute number."""
    found, offset = {}, 20
    while offset < len(reply):
        attr_type, length = reply[offset], reply[offset + 1]
        value = reply[offset + 2 : offset + length]
        if attr_type == ATTR_VENDOR_SPECIFIC and len(value) >= 6:
            vendor = struct.unpack("!I", value[:4])[0]
            if vendor == VENDOR_FREERADIUS:
                found[value[4]] = value[6 : 4 + value[5]]
        offset += length
    return found


def _non_loopback_address() -> str | None:
    """This network namespace's own non-loopback IPv4 address, if any."""
    try:
        address = socket.gethostbyname(socket.gethostname())
    except OSError:
        return None
    return None if address.startswith("127.") else address


def test_status_server_returns_statistics():
    packet_id, authenticator, raw = _status_request(STATUS_SECRET)

    reply = _send(raw, RADIUS_HOST)

    assert reply is not None, "no reply to Status-Server from the monitoring network"
    assert reply[0] == ACCESS_ACCEPT, f"expected Access-Accept, got code {reply[0]}"
    assert reply[1] == packet_id, "reply id does not match request id"
    expected = hashlib.md5(
        reply[:4] + authenticator + reply[20:] + STATUS_SECRET
    ).digest()
    assert reply[4:20] == expected, "Response Authenticator is invalid (wrong secret?)"
    stats = _freeradius_attrs(reply)
    assert FR_TOTAL_ACCESS_REQUESTS in stats, (
        f"reply has no FreeRADIUS-Total-Access-Requests; got attributes {sorted(stats)}"
    )
    assert len(stats[FR_TOTAL_ACCESS_REQUESTS]) == 4


def test_status_server_ignores_unauthorized_source():
    source = _non_loopback_address()
    if source is None:
        pytest.skip("no non-loopback address to send from")
    _, _, raw = _status_request(STATUS_SECRET)

    reply = _send(raw, source, source=source, timeout=2)

    assert reply is None, f"Status-Server from {source} (outside the monitoring network) got a reply"
