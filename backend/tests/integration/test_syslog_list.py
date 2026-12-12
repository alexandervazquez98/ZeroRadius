"""
Integration tests: GET /syslog list (#136).

The list is limited to a time window (default the last 8 h, at most 8 h) and
paginates with a keyset cursor instead of OFFSET + an exact COUNT(*), which
scanned the whole table on every page. The session-scoped test DB is shared
with other tests, so every query filters on this module's 203.0.113.0/24 IPs.
"""

import csv
import io
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app.models.models import Nas, SyslogEvent

_NET = "203.0.113."


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


async def _add(db, device_ip, received_at, message="list probe", severity=6):
    # Explicit id: SQLite does not autoincrement the BIGINT primary key.
    next_id = (await db.execute(select(func.coalesce(func.max(SyslogEvent.id), 0)))).scalar() + 1
    db.add(
        SyslogEvent(
            id=next_id,
            received_at=received_at,
            device_ip=device_ip,
            facility=16,
            severity=severity,
            program="test",
            message=message,
        )
    )
    await db.commit()
    return next_id


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


async def _get(client, token, **params):
    return await client.get("/syslog", params=params, headers=_auth(token))


class TestTimeWindow:
    async def test_default_window_is_last_8_hours(self, async_client, superadmin_token, test_db):
        now = _now()
        await _add(test_db, _NET + "1", now - timedelta(hours=1), "recent")
        await _add(test_db, _NET + "1", now - timedelta(hours=9), "too old")

        resp = await _get(async_client, superadmin_token, device_ip=_NET + "1")
        assert resp.status_code == 200
        body = resp.json()
        assert [e["message"] for e in body["events"]] == ["recent"]
        assert body["max_range_hours"] == 8
        start = datetime.fromisoformat(body["start_date"])
        end = datetime.fromisoformat(body["end_date"])
        assert end - start == timedelta(hours=8)

    async def test_window_longer_than_8_hours_is_rejected(self, async_client, superadmin_token):
        now = _now()
        resp = await _get(
            async_client, superadmin_token,
            start_date=_iso(now - timedelta(hours=9)), end_date=_iso(now),
        )
        assert resp.status_code == 422
        assert resp.json()["detail"] == "The time range cannot exceed 8 hours."

    async def test_end_before_start_is_rejected(self, async_client, superadmin_token):
        now = _now()
        resp = await _get(
            async_client, superadmin_token,
            start_date=_iso(now), end_date=_iso(now - timedelta(hours=1)),
        )
        assert resp.status_code == 422
        assert resp.json()["detail"] == "end_date must be after start_date."

    async def test_start_only_covers_the_next_8_hours(self, async_client, superadmin_token, test_db):
        base = _now() - timedelta(days=3)
        await _add(test_db, _NET + "2", base + timedelta(hours=7), "inside")
        await _add(test_db, _NET + "2", base + timedelta(hours=9), "outside")

        resp = await _get(async_client, superadmin_token, device_ip=_NET + "2", start_date=_iso(base))
        body = resp.json()
        assert [e["message"] for e in body["events"]] == ["inside"]
        assert datetime.fromisoformat(body["end_date"]) == base + timedelta(hours=8)

    async def test_end_only_covers_the_previous_8_hours(self, async_client, superadmin_token, test_db):
        end = _now() - timedelta(days=4)
        await _add(test_db, _NET + "3", end - timedelta(hours=7), "inside")
        await _add(test_db, _NET + "3", end - timedelta(hours=9), "outside")

        resp = await _get(async_client, superadmin_token, device_ip=_NET + "3", end_date=_iso(end))
        assert [e["message"] for e in resp.json()["events"]] == ["inside"]

    async def test_old_8_hour_window_is_allowed(self, async_client, superadmin_token, test_db):
        start = _now() - timedelta(days=30)
        await _add(test_db, _NET + "4", start + timedelta(hours=1), "last month")

        resp = await _get(
            async_client, superadmin_token, device_ip=_NET + "4",
            start_date=_iso(start), end_date=_iso(start + timedelta(hours=8)),
        )
        assert resp.status_code == 200
        assert [e["message"] for e in resp.json()["events"]] == ["last month"]


class TestKeysetPagination:
    async def test_pages_follow_the_cursor_without_gaps(self, async_client, superadmin_token, test_db):
        now = _now()
        for n in range(5):
            await _add(test_db, _NET + "10", now - timedelta(minutes=n + 1), f"p{n}")

        seen, cursor, pages = [], None, 0
        while True:
            params = {"device_ip": _NET + "10", "limit": 2}
            if cursor:
                params["cursor"] = cursor
            body = (await _get(async_client, superadmin_token, **params)).json()
            assert body["total"] == 5
            seen += [e["message"] for e in body["events"]]
            pages += 1
            cursor = body["next_cursor"]
            assert body["has_more"] is (cursor is not None)
            if not body["has_more"]:
                break
        assert seen == ["p0", "p1", "p2", "p3", "p4"]
        assert pages == 3

    async def test_events_with_the_same_timestamp_are_not_skipped(
        self, async_client, superadmin_token, test_db
    ):
        same = _now() - timedelta(minutes=30)
        ids = [await _add(test_db, _NET + "11", same, f"t{n}") for n in range(3)]

        first = (await _get(async_client, superadmin_token, device_ip=_NET + "11", limit=2)).json()
        second = (
            await _get(
                async_client, superadmin_token, device_ip=_NET + "11", limit=2,
                cursor=first["next_cursor"],
            )
        ).json()
        got = [e["id"] for e in first["events"] + second["events"]]
        assert got == sorted(ids, reverse=True)
        assert second["has_more"] is False

    async def test_invalid_cursor_is_rejected(self, async_client, superadmin_token):
        resp = await _get(async_client, superadmin_token, cursor="not-a-cursor")
        assert resp.status_code == 422
        assert resp.json()["detail"] == "Invalid cursor."


class TestFilters:
    async def test_device_ip_prefix_matches_and_wildcards_are_literal(
        self, async_client, superadmin_token, test_db
    ):
        now = _now() - timedelta(minutes=5)
        await _add(test_db, _NET + "20", now, "a")
        await _add(test_db, _NET + "21", now, "b")

        resp = await _get(async_client, superadmin_token, device_ip=_NET + "2")
        assert {"a", "b"} <= {e["message"] for e in resp.json()["events"]}
        # "_" and "%" are not wildcards: "203_0" must not match "203.0".
        resp = await _get(async_client, superadmin_token, device_ip="203_0.113.2")
        assert resp.json()["events"] == []

    async def test_message_filter_is_case_insensitive_substring(
        self, async_client, superadmin_token, test_db
    ):
        await _add(test_db, _NET + "30", _now() - timedelta(minutes=5), "Link DOWN on ether2")
        resp = await _get(async_client, superadmin_token, device_ip=_NET + "30", message="link down")
        assert [e["message"] for e in resp.json()["events"]] == ["Link DOWN on ether2"]

    async def test_severity_filter_still_applies(self, async_client, superadmin_token, test_db):
        now = _now() - timedelta(minutes=5)
        await _add(test_db, _NET + "31", now, "notice", severity=5)
        await _add(test_db, _NET + "31", now, "info", severity=6)
        resp = await _get(async_client, superadmin_token, device_ip=_NET + "31", severity=5)
        assert [e["message"] for e in resp.json()["events"]] == ["notice"]

    async def test_requires_authentication(self, async_client):
        assert (await async_client.get("/syslog")).status_code == 401


class TestNasName:
    """Each event carries the registered NAS shortname for its device IP (#187)."""

    async def test_event_from_registered_nas_has_its_name(
        self, async_client, superadmin_token, test_db
    ):
        test_db.add(Nas(nasname=_NET + "140", shortname="core-sw-40", secret="a" * 32, type="other"))
        await test_db.commit()
        await _add(test_db, _NET + "140", _now() - timedelta(minutes=5), "from nas")

        resp = await _get(async_client, superadmin_token, device_ip=_NET + "140")
        assert resp.status_code == 200
        assert [(e["message"], e["nas_name"]) for e in resp.json()["events"]] == [
            ("from nas", "core-sw-40")
        ]

    async def test_event_from_unregistered_ip_has_null_name(
        self, async_client, superadmin_token, test_db
    ):
        await _add(test_db, _NET + "141", _now() - timedelta(minutes=5), "unknown device")

        resp = await _get(async_client, superadmin_token, device_ip=_NET + "141")
        assert [(e["message"], e["nas_name"]) for e in resp.json()["events"]] == [
            ("unknown device", None)
        ]

    async def test_name_is_set_on_every_page(self, async_client, superadmin_token, test_db):
        test_db.add(Nas(nasname=_NET + "142", shortname="ap-42", secret="a" * 32, type="other"))
        await test_db.commit()
        now = _now() - timedelta(minutes=5)
        await _add(test_db, _NET + "142", now - timedelta(seconds=1), "older")
        await _add(test_db, _NET + "142", now, "newer")

        first = (await _get(async_client, superadmin_token, device_ip=_NET + "142", limit=1)).json()
        second = (
            await _get(
                async_client, superadmin_token,
                device_ip=_NET + "142", limit=1, cursor=first["next_cursor"],
            )
        ).json()
        assert [(e["message"], e["nas_name"]) for e in first["events"] + second["events"]] == [
            ("newer", "ap-42"),
            ("older", "ap-42"),
        ]


class TestTotal:
    async def test_total_counts_the_filtered_window_not_the_page(
        self, async_client, superadmin_token, test_db
    ):
        now = _now()
        for n in range(3):
            await _add(test_db, _NET + "40", now - timedelta(minutes=n + 1), f"t{n}", severity=3)
        await _add(test_db, _NET + "40", now - timedelta(minutes=5), "other sev", severity=6)
        await _add(test_db, _NET + "40", now - timedelta(hours=9), "outside window", severity=3)

        body = (await _get(
            async_client, superadmin_token, device_ip=_NET + "40", severity=3, limit=1
        )).json()
        assert body["total"] == 3
        assert len(body["events"]) == 1

        second = (await _get(
            async_client, superadmin_token, device_ip=_NET + "40", severity=3, limit=1,
            cursor=body["next_cursor"],
        )).json()
        assert second["total"] == 3


async def _export(client, token, **params):
    return await client.get("/syslog/export", params=params, headers=_auth(token))


def _rows(resp):
    return list(csv.DictReader(io.StringIO(resp.text)))


class TestExport:
    async def test_exports_every_filtered_event_as_csv(self, async_client, superadmin_token, test_db):
        now = _now()
        test_db.add(Nas(nasname=_NET + "50", shortname="export-sw", secret="a" * 32, type="other"))
        await test_db.commit()
        for n in range(3):
            await _add(test_db, _NET + "50", now - timedelta(minutes=n + 1), f"e{n}", severity=4)
        await _add(test_db, _NET + "50", now - timedelta(minutes=2), "skip sev", severity=6)
        await _add(test_db, _NET + "51", now - timedelta(minutes=2), "skip ip", severity=4)

        resp = await _export(async_client, superadmin_token, device_ip=_NET + "50", severity=4)
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/csv")
        assert "attachment; filename=syslog_" in resp.headers["content-disposition"]
        assert resp.headers["x-export-truncated"] == "false"
        assert resp.headers["x-export-row-count"] == "3"
        rows = _rows(resp)
        assert [r["message"] for r in rows] == ["e0", "e1", "e2"]
        assert rows[0]["nas_name"] == "export-sw"
        assert rows[0]["severity"] == "4"
        assert list(rows[0].keys()) == [
            "received_at_utc", "device_ip", "nas_name", "facility", "severity",
            "program", "message", "hash",
        ]

    async def test_export_respects_the_window_limit(self, async_client, superadmin_token):
        now = _now()
        resp = await _export(
            async_client, superadmin_token,
            start_date=_iso(now - timedelta(hours=9)), end_date=_iso(now),
        )
        assert resp.status_code == 422
        assert resp.json()["detail"] == "The time range cannot exceed 8 hours."

    async def test_export_marks_truncation(self, async_client, superadmin_token, test_db, monkeypatch):
        from app.routers import syslog as syslog_router

        monkeypatch.setattr(syslog_router, "SYSLOG_EXPORT_MAX_ROWS", 2)
        now = _now()
        for n in range(3):
            await _add(test_db, _NET + "52", now - timedelta(minutes=n + 1), f"x{n}")

        resp = await _export(async_client, superadmin_token, device_ip=_NET + "52")
        assert resp.headers["x-export-truncated"] == "true"
        assert [r["message"] for r in _rows(resp)] == ["x0", "x1"]

    async def test_export_neutralizes_spreadsheet_formulas(
        self, async_client, superadmin_token, test_db
    ):
        await _add(test_db, _NET + "53", _now() - timedelta(minutes=1), "=HYPERLINK(\"x\")")
        resp = await _export(async_client, superadmin_token, device_ip=_NET + "53")
        assert _rows(resp)[0]["message"] == "'=HYPERLINK(\"x\")"

    async def test_export_requires_authentication(self, async_client):
        resp = await async_client.get("/syslog/export")
        assert resp.status_code == 401
