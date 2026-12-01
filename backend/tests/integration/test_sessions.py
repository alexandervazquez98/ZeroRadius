"""
Integration tests: /sessions/active endpoint.

Verifies:
- Any authenticated role can read active sessions (returns 200 + list)
- Unauthenticated requests are rejected
"""

import pytest


class TestSessionsRead:
    """GET /sessions/active — all authenticated roles."""

    async def test_superadmin_can_read_sessions(self, async_client, superadmin_token):
        resp = await async_client.get(
            "/sessions/active",
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert resp.status_code == 200
        assert isinstance(resp.json(), list)

    async def test_helpdesk_can_read_sessions(self, async_client, helpdesk_token):
        resp = await async_client.get(
            "/sessions/active",
            headers={"Authorization": f"Bearer {helpdesk_token}"},
        )
        assert resp.status_code == 200

    async def test_readonly_can_read_sessions(self, async_client, readonly_token):
        resp = await async_client.get(
            "/sessions/active",
            headers={"Authorization": f"Bearer {readonly_token}"},
        )
        assert resp.status_code == 200

    async def test_unauthenticated_cannot_read_sessions(self, async_client):
        resp = await async_client.get("/sessions/active")
        assert resp.status_code in (401, 403)


# ---------------------------------------------------------------------------
# Session content (#issue: accounting never reached radacct)
# ---------------------------------------------------------------------------

from datetime import datetime, timedelta, timezone  # noqa: E402

from sqlalchemy import func, insert, select  # noqa: E402

from app.models.models import Nas, RadAcct  # noqa: E402

_NAS_IP = "203.0.113.41"
_UNKNOWN_NAS_IP = "203.0.113.42"


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def _add_acct(db, uniqueid, nas_ip, *, stopped=False, **fields):
    # Explicit id: SQLite does not autoincrement the BIGINT primary key.
    next_id = (
        await db.execute(select(func.coalesce(func.max(RadAcct.radacctid), 0)))
    ).scalar() + 1
    start = _now() - timedelta(minutes=30)
    # Core insert: the ORM validator on callingstationid only accepts MACs, but
    # NAS send the administrator's source IP there and FreeRADIUS writes it as is.
    await db.execute(
        insert(RadAcct).values(
            radacctid=next_id,
            acctsessionid=uniqueid,
            acctuniqueid=uniqueid,
            username=fields.pop("username", "netadmin"),
            nasipaddress=nas_ip,
            acctstarttime=start,
            acctstoptime=start + timedelta(minutes=5) if stopped else None,
            callingstationid=fields.pop("callingstationid", "198.51.100.77"),
            framedipaddress="",
            **fields,
        )
    )
    await db.commit()


@pytest.fixture
async def accounting_rows(test_db):
    exists = await test_db.execute(select(Nas.id).where(Nas.nasname == _NAS_IP))
    if exists.first() is None:
        test_db.add(
            Nas(nasname=_NAS_IP, shortname="core-sw-41", secret="s" * 32, type="cisco")
        )
        await test_db.commit()
    present = await test_db.execute(
        select(RadAcct.acctuniqueid).where(RadAcct.acctuniqueid.like("sess-test-%"))
    )
    if not present.first():
        await _add_acct(
            test_db,
            "sess-test-open",
            _NAS_IP,
            servicetype="Login-User",
            nasidentifier="CORE-SW-41",
            acctsessiontime=600,
            node_name="radius-a",
        )
        await _add_acct(test_db, "sess-test-closed", _NAS_IP, stopped=True)
        await _add_acct(test_db, "sess-test-unknown-nas", _UNKNOWN_NAS_IP)


class TestSessionsContent:
    """GET /sessions/active returns what the NAS actually report."""

    async def _active(self, async_client, token):
        resp = await async_client.get(
            "/sessions/active", headers={"Authorization": f"Bearer {token}"}
        )
        assert resp.status_code == 200
        return {s["acctuniqueid"]: s for s in resp.json() if s["acctuniqueid"].startswith("sess-test-")}

    async def test_regression_only_open_sessions_are_listed(
        self, async_client, superadmin_token, accounting_rows
    ):
        sessions = await self._active(async_client, superadmin_token)
        assert set(sessions) == {"sess-test-open", "sess-test-unknown-nas"}

    async def test_session_includes_nas_name_and_source_ip(
        self, async_client, superadmin_token, accounting_rows
    ):
        s = (await self._active(async_client, superadmin_token))["sess-test-open"]
        assert s["username"] == "netadmin"
        assert s["nasipaddress"] == _NAS_IP
        assert s["nas_name"] == "core-sw-41"
        assert s["nasidentifier"] == "CORE-SW-41"
        assert s["callingstationid"] == "198.51.100.77"
        assert s["servicetype"] == "Login-User"
        assert s["session_time"] == 600

    async def test_session_includes_the_node_that_handled_it(
        self, async_client, superadmin_token, accounting_rows
    ):
        sessions = await self._active(async_client, superadmin_token)
        assert sessions["sess-test-open"]["node_name"] == "radius-a"
        assert sessions["sess-test-unknown-nas"]["node_name"] is None

    async def test_unregistered_nas_has_no_name(
        self, async_client, superadmin_token, accounting_rows
    ):
        s = (await self._active(async_client, superadmin_token))["sess-test-unknown-nas"]
        assert s["nas_name"] is None
        assert s["nasipaddress"] == _UNKNOWN_NAS_IP
