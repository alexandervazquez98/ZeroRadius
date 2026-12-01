"""Accounting-Request → radacct, through FreeRADIUS and MariaDB.

Regression for the 2.x-style accounting queries that FreeRADIUS 3 ignored, so
radacct stayed empty while every Accounting-Request was answered.

Needs the RADIUS test stack plus direct DB access to read radacct:
RADIUS_TEST_DB_HOST/PORT/USER/PASS/NAME (defaults match docker-compose.test.yml).
Skips when PyMySQL is missing or the DB is unreachable.
"""

import os
import time
import uuid

import pytest
from pyrad import packet
from pyrad.client import Client

from conftest import RADIUS_HOST, RADIUS_SECRET, send_access_request

pymysql = pytest.importorskip("pymysql")

pytestmark = pytest.mark.radius

RADIUS_ACCT_PORT = int(os.getenv("RADIUS_ACCT_PORT", "1813"))
# Dedicated NAS-IP-Address so Accounting-On only closes this module's sessions.
ACCT_NAS_IP = os.getenv("RADIUS_ACCT_NAS_IP", "192.0.2.250")
# NODE_NAME of the FreeRADIUS node under test (docker-compose default: node-1).
NODE_NAME = os.getenv("RADIUS_TEST_NODE_NAME", "node-1")

START, STOP, INTERIM, ACCOUNTING_ON = 1, 2, 3, 7
LOGIN_USER = 1
USER_REQUEST = 1


@pytest.fixture(scope="module")
def db():
    try:
        conn = pymysql.connect(
            host=os.getenv("RADIUS_TEST_DB_HOST", "127.0.0.1"),
            port=int(os.getenv("RADIUS_TEST_DB_PORT", "3307")),
            user=os.getenv("RADIUS_TEST_DB_USER", "test_user"),
            password=os.getenv("RADIUS_TEST_DB_PASS", "test_password"),
            database=os.getenv("RADIUS_TEST_DB_NAME", "zeroradius_test"),
            autocommit=True,
            cursorclass=pymysql.cursors.DictCursor,
            connect_timeout=3,
        )
    except pymysql.err.OperationalError as exc:
        pytest.skip(f"radacct DB not reachable: {exc}")
    yield conn
    conn.close()


@pytest.fixture(scope="module")
def acct_client(radius_dict, skip_if_no_radius):
    client = Client(
        server=RADIUS_HOST,
        acctport=RADIUS_ACCT_PORT,
        secret=RADIUS_SECRET,
        dict=radius_dict,
    )
    client.timeout = 3
    client.retries = 1
    return client


def _send(client, status, session_id, event_ts, **attrs):
    req = client.CreateAcctPacket()
    user = attrs.pop("user", "acct_admin")
    if user is not None:
        req["User-Name"] = user
    req["Acct-Status-Type"] = status
    req["NAS-IP-Address"] = ACCT_NAS_IP
    req["Event-Timestamp"] = event_ts
    req["Acct-Delay-Time"] = 0
    if session_id is not None:
        req["Acct-Session-Id"] = session_id
    for name, value in attrs.items():
        req[name.replace("_", "-")] = value
    reply = client.SendPacket(req)
    assert reply.code == packet.AccountingResponse
    return reply


def _rows(db, session_id):
    with db.cursor() as cur:
        cur.execute(
            "SELECT username, nasipaddress, nasidentifier, callingstationid, servicetype,"
            " UNIX_TIMESTAMP(acctstarttime) AS start_ts, UNIX_TIMESTAMP(acctstoptime) AS stop_ts,"
            " acctsessiontime, acctterminatecause, node_name"
            " FROM radacct WHERE acctsessionid = %s",
            (session_id,),
        )
        return cur.fetchall()


def _session_id():
    return f"zr-acct-{uuid.uuid4().hex[:12]}"


ADMIN_LOGIN = {
    "Service_Type": LOGIN_USER,
    "Calling_Station_Id": "198.51.100.77",
    "NAS_Identifier": "ACCT-TEST-SW",
}


def test_regression_start_creates_open_session(acct_client, db):
    sid, ts = _session_id(), int(time.time()) - 60
    _send(acct_client, START, sid, ts, **ADMIN_LOGIN)

    rows = _rows(db, sid)
    assert len(rows) == 1
    row = rows[0]
    assert row["username"] == "acct_admin"
    assert row["nasipaddress"] == ACCT_NAS_IP
    assert row["nasidentifier"] == "ACCT-TEST-SW"
    assert row["callingstationid"] == "198.51.100.77"
    assert row["servicetype"] == "Login-User"
    assert int(row["start_ts"]) == ts
    assert row["stop_ts"] is None


def test_stop_closes_the_session(acct_client, db):
    sid, ts = _session_id(), int(time.time()) - 600
    _send(acct_client, START, sid, ts, **ADMIN_LOGIN)
    _send(
        acct_client, STOP, sid, ts + 300,
        Acct_Session_Time=300, Acct_Terminate_Cause=USER_REQUEST, **ADMIN_LOGIN,
    )

    rows = _rows(db, sid)
    assert len(rows) == 1
    assert int(rows[0]["stop_ts"]) == ts + 300
    assert rows[0]["acctsessiontime"] == 300
    assert rows[0]["acctterminatecause"] == "User-Request"


def test_retransmitted_start_does_not_duplicate(acct_client, db):
    sid, ts = _session_id(), int(time.time()) - 60
    _send(acct_client, START, sid, ts, **ADMIN_LOGIN)
    _send(acct_client, START, sid, ts, **ADMIN_LOGIN)

    assert len(_rows(db, sid)) == 1


def test_stop_without_start_records_closed_session(acct_client, db):
    sid, ts = _session_id(), int(time.time()) - 60
    _send(
        acct_client, STOP, sid, ts,
        Acct_Session_Time=120, Acct_Terminate_Cause=USER_REQUEST, **ADMIN_LOGIN,
    )

    rows = _rows(db, sid)
    assert len(rows) == 1
    assert int(rows[0]["start_ts"]) == ts - 120
    assert int(rows[0]["stop_ts"]) == ts


def test_interim_without_start_records_open_session(acct_client, db):
    sid, ts = _session_id(), int(time.time()) - 60
    _send(acct_client, INTERIM, sid, ts, Acct_Session_Time=30, **ADMIN_LOGIN)

    rows = _rows(db, sid)
    assert len(rows) == 1
    assert int(rows[0]["start_ts"]) == ts - 30
    assert rows[0]["stop_ts"] is None


def test_accounting_on_closes_the_nas_open_sessions(acct_client, db):
    sid, ts = _session_id(), int(time.time()) - 600
    _send(acct_client, START, sid, ts, **ADMIN_LOGIN)
    _send(acct_client, ACCOUNTING_ON, None, ts + 100, user=None, NAS_Identifier="ACCT-TEST-SW")

    rows = _rows(db, sid)
    assert int(rows[0]["stop_ts"]) == ts + 100
    assert rows[0]["acctterminatecause"] == "NAS-Reboot"


def test_every_accounting_insert_records_the_node(acct_client, db):
    ts = int(time.time()) - 600
    start_sid, stop_sid, interim_sid = _session_id(), _session_id(), _session_id()
    _send(acct_client, START, start_sid, ts, **ADMIN_LOGIN)
    _send(acct_client, STOP, stop_sid, ts, Acct_Session_Time=30, **ADMIN_LOGIN)
    _send(acct_client, INTERIM, interim_sid, ts, Acct_Session_Time=30, **ADMIN_LOGIN)

    for sid in (start_sid, stop_sid, interim_sid):
        assert [r["node_name"] for r in _rows(db, sid)] == [NODE_NAME]


def test_post_auth_log_records_the_node(radius_client, skip_if_no_radius, db):
    user = f"zr-node-{uuid.uuid4().hex[:10]}"
    # Unknown user: rejected, and Post-Auth-Type REJECT still logs it.
    send_access_request(radius_client, user, "wrong-password", ACCT_NAS_IP)

    with db.cursor() as cur:
        cur.execute("SELECT node_name FROM radpostauth WHERE username = %s", (user,))
        assert [r["node_name"] for r in cur.fetchall()] == [NODE_NAME]
