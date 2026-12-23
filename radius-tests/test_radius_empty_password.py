"""An empty password is rejected and recorded apart from a wrong one (#334).

RouterOS sends an empty password before the real one on every SSH login.

Relies on `radius-tests/fixtures/seed_mikrotik.sql` (user `mt.nt`, password
`testpassword`) and on direct DB access, as test_radius_accounting.py.

pyrad has no MS-CHAP client: the responses below were computed once for a fixed
challenge and `mt.nt` with code checked against the RFC 2759 example.
"""

import secrets

import pytest
from pyrad import packet

from conftest import send_access_request
from test_radius_accounting import _wait, db  # noqa: F401 (fixture)

pytestmark = pytest.mark.radius

NAS = "192.0.2.30"
USER = "mt.nt"
MICROSOFT = 311
MS_CHAP_RESPONSE, MS_CHAP_ERROR, MS_CHAP_CHALLENGE, MS_CHAP2_RESPONSE, MS_CHAP2_SUCCESS = 1, 2, 11, 25, 26
CHALLENGE = bytes.fromhex("5B5D7C7D7B3F2F3E3C2C602132262628")
PEER = bytes.fromhex("21402324255E262A28295F2B3A337C7E")
IDENT = 7
RESPONSES = {
    ("v2", "empty"): "3628c650948a7b1bfe271e7a2ec749f58993ea6d5dfb3360",
    ("v2", "right"): "3637728336e5072479f1e7bf5d22324628cfb25784946564",
    ("v2", "wrong"): "ca339deeacaad259ca339deeacaad259503db781df1e087c",
    ("v1", "empty"): "54803e1f84fca545f84ceb1f31b570daa08cf6e3bd751766",
    ("v1", "right"): "366cfaa176ae0a342d7e071726e38c22ce6628dddd49c661",
    ("v1", "wrong"): "a14d930cf0b70f59a14d930cf0b70f5903be5e5032642226",
}
# pyrad sends "" as an attribute with no content; "\0" pads it to 16 bytes, as RFC 2865 asks.
PAP = {"empty": "", "padded": "\0", "right": "testpassword", "wrong": "not-the-password"}


@pytest.fixture
def station():
    return f"probe-{secrets.token_hex(6)}"


def login(client, method, password, station, user=USER):
    if method == "pap":
        return send_access_request(client, user, PAP[password], NAS, calling_station_id=station)
    req = client.CreateAuthPacket(code=packet.AccessRequest, User_Name=user)
    req["NAS-IP-Address"] = NAS
    req["Calling-Station-Id"] = station
    nt = bytes.fromhex(RESPONSES[method, password])
    if method == "v2":
        req[(MICROSOFT, MS_CHAP_CHALLENGE)] = [CHALLENGE]
        req[(MICROSOFT, MS_CHAP2_RESPONSE)] = [bytes([IDENT, 0]) + PEER + bytes(8) + nt]
    else:
        req[(MICROSOFT, MS_CHAP_CHALLENGE)] = [CHALLENGE[:8]]
        req[(MICROSOFT, MS_CHAP_RESPONSE)] = [bytes([IDENT, 1]) + bytes(24) + nt]
    return client.SendPacket(req)


def recorded(db, station, count=1):  # noqa: F811
    def read():
        with db.cursor() as cur:
            cur.execute(
                "SELECT reply, event_source FROM radpostauth WHERE calling_station_id = %s ORDER BY id", (station,)
            )
            return [(r["reply"], r["event_source"]) for r in cur.fetchall()]

    return _wait(read, lambda rows: len(rows) >= count)


def microsoft(reply):
    return {key[1]: values for key, values in dict.items(reply) if isinstance(key, tuple) and key[0] == MICROSOFT}


@pytest.mark.parametrize("method, password", [("pap", "empty"), ("pap", "padded"), ("v1", "empty"), ("v2", "empty")])
def test_empty_password_is_rejected_and_recorded_as_such(radius_client, db, station, method, password):  # noqa: F811
    assert login(radius_client, method, password, station).code == packet.AccessReject
    assert recorded(db, station) == [("Access-Reject", "empty-password")]


@pytest.mark.parametrize("method", ["pap", "v1", "v2"])
def test_wrong_password_stays_a_rejection_when_the_right_one_follows(radius_client, db, station, method):  # noqa: F811
    assert login(radius_client, method, "wrong", station).code == packet.AccessReject
    assert login(radius_client, method, "right", station).code == packet.AccessAccept
    assert sorted(set(recorded(db, station, 2))) == [("Access-Accept", "radius"), ("Access-Reject", "radius")]


@pytest.mark.parametrize("method", ["pap", "v2"])
def test_empty_password_of_an_unknown_user_is_rejected(radius_client, db, station, method):  # noqa: F811
    assert login(radius_client, method, "empty", station, user="mt.unknown").code == packet.AccessReject
    # The v2 response is computed for mt.nt, so for another name it is just wrong.
    assert recorded(db, station) == [("Access-Reject", "empty-password" if method == "pap" else "radius")]


@pytest.mark.parametrize("password", ["empty", "wrong"])
@pytest.mark.parametrize("method", ["v1", "v2"])
def test_the_device_receives_the_same_mschap_rejection(radius_client, station, method, password):
    """Exactly one error with the ident of the request, and nothing of a success."""
    reply = login(radius_client, method, password, station)
    assert reply.code == packet.AccessReject
    attrs = microsoft(reply)
    assert list(attrs) == [MS_CHAP_ERROR], attrs
    assert len(attrs[MS_CHAP_ERROR]) == 1
    error = attrs[MS_CHAP_ERROR][0]
    assert error[0] == IDENT and error[1:].startswith(b"E=691 R=1")


def test_right_password_still_gets_the_mschap_success(radius_client, station):
    reply = login(radius_client, "v2", "right", station)
    assert reply.code == packet.AccessAccept
    assert MS_CHAP2_SUCCESS in microsoft(reply)


def test_a_wrong_chap_password_is_a_rejection(radius_client, db, station):  # noqa: F811
    req = radius_client.CreateAuthPacket(code=packet.AccessRequest, User_Name=USER)
    req["NAS-IP-Address"] = NAS
    req["Calling-Station-Id"] = station
    req[3] = [bytes([IDENT]) + bytes(16)]  # CHAP-Password, not in the test dictionary
    assert radius_client.SendPacket(req).code == packet.AccessReject
    assert recorded(db, station) == [("Access-Reject", "radius")]


def test_a_client_cannot_label_its_own_rejection(radius_client, db, station):  # noqa: F811
    """The label comes from the server, whatever the user name says."""
    assert login(radius_client, "pap", "wrong", station, user="empty-password").code == packet.AccessReject
    assert recorded(db, station) == [("Access-Reject", "radius")]
