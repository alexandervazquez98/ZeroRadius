"""Config history, diffs and notifications (#269)."""

from __future__ import annotations

import datetime
import json

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.models import (
    AppAuditLog,
    Module,
    Nas,
    NasBackupStatus,
    NasManagement,
    Notification,
    SyslogEvent,
)
from app.services import config_history, oxidized

TOKEN = "ox-token-0123456789abcdef0123456789"
HDR = {"X-ZR-Oxidized-Token": TOKEN}
OLD = "a" * 40
MID = "b" * 40
NEW = "c" * 40


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def utc(*args) -> datetime.datetime:
    return datetime.datetime(*args)


class FakeRepo:
    """Stands in for git inside the Oxidized container."""

    def __init__(self, versions: dict[str, tuple[datetime.datetime, str]]):
        self.versions = versions  # oid -> (commit time UTC, content)
        self.running = True

    def log(self, node: str, limit: int):
        if not self.running:
            raise config_history.OxidizedNotRunning()
        ordered = sorted(self.versions.items(), key=lambda kv: kv[1][0], reverse=True)
        return [(oid, when) for oid, (when, _) in ordered[:limit]]

    def show(self, node: str, oid: str) -> str:
        if not self.running:
            raise config_history.OxidizedNotRunning()
        if oid not in self.versions:
            raise config_history.VersionNotFound(oid)
        return self.versions[oid][1]


V_OLD = "hostname sw\n!\ninterface Gi1/0/1\n description uplink\n!\n" + "".join(f"line {i}\n" for i in range(20)) + "end\n"
V_MID = V_OLD.replace(" description uplink", " description core uplink")
V_NEW = V_MID.replace("line 19\n", "line 19\nntp server 192.0.2.1\n").replace("line 0\n", "")


@pytest.fixture
async def maker(test_engine):
    m = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def wipe():
        async with m() as db:
            await db.execute(delete(Notification).where(Notification.source == "config_backup"))
            await db.execute(delete(NasBackupStatus))
            await db.execute(delete(NasManagement))
            await db.execute(delete(Module))
            await db.execute(text("DELETE FROM syslog_events WHERE device_ip LIKE '192.0.2.%'"))
            await db.execute(delete(Nas).where(Nas.nasname.like("192.0.2.%")))
            await db.commit()

    await wipe()
    yield m
    await wipe()


@pytest.fixture
def repo(monkeypatch):
    r = FakeRepo({
        OLD: (utc(2026, 12, 20, 10, 0, 0), V_OLD),
        MID: (utc(2026, 12, 20, 12, 0, 0), V_MID),
        NEW: (utc(2026, 12, 20, 14, 0, 0), V_NEW),
    })
    monkeypatch.setattr(config_history, "repo", r)
    return r


@pytest.fixture
async def on(maker, monkeypatch):
    monkeypatch.setenv("ZR_VAULT_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("OXIDIZED_API_TOKEN", TOKEN)
    monkeypatch.setenv("OXIDIZED_HOST", "127.0.0.1")
    monkeypatch.setattr(oxidized, "container_state", lambda: "running")
    async with maker() as db:
        db.add(Module(key="device_access", enabled=True, updated_by="t"))
        db.add(Module(key="config_backup", enabled=True, updated_by="t"))
        await db.commit()


async def add_nas(maker, nasname="192.0.2.40", shortname="sw-core", mgmt_ip=None) -> int:
    async with maker() as db:
        nas = Nas(nasname=nasname, shortname=shortname, secret="s", type="cisco")
        db.add(nas)
        await db.flush()
        db.add(NasManagement(nas_id=nas.id, vendor="cisco", model="ios", mgmt_ip=mgmt_ip,
                             protocol="ssh", backup_enabled=True, updated_by="t"))
        await db.commit()
        return nas.id


async def add_syslog(maker, ip, when, program, message):
    async with maker() as db:
        # Explicit id: SQLite does not autoincrement the BIGINT primary key.
        next_id = (await db.execute(select(func.coalesce(func.max(SyslogEvent.id), 0)))).scalar() + 1
        db.add(SyslogEvent(id=next_id, received_at=when, device_ip=ip, facility=23, severity=5,
                           program=program, message=message))
        await db.commit()


# ── versions: who changed what and when (S1, S5) ──────────────────────────────


async def test_versions_list_changes_between_commits(async_client, auditor_token, maker, on, repo):
    nas_id = await add_nas(maker, mgmt_ip="192.0.2.41")
    await add_syslog(maker, "192.0.2.40", utc(2026, 12, 20, 11, 58), "%SYS-5-CONFIG_I", "Configured from console by alex on vty0")
    await add_syslog(maker, "192.0.2.41", utc(2026, 12, 20, 13, 59), "%SYS-5-CONFIG_I", "Configured from console by maria on vty1")
    await add_syslog(maker, "192.0.2.40", utc(2026, 12, 20, 13, 30), "%LINK-3-UPDOWN", "Interface Gi1/0/2, changed state to up")
    await add_syslog(maker, "198.51.100.1", utc(2026, 12, 20, 13, 0), "%SYS-5-CONFIG_I", "Configured from console by other")

    resp = await async_client.get(f"/config-backup/nas/{nas_id}/versions", headers=auth(auditor_token))

    assert resp.status_code == 200
    body = resp.json()
    assert body["nas_id"] == nas_id
    assert body["shortname"] == "sw-core"
    assert [v["oid"] for v in body["versions"]] == [NEW, MID, OLD]
    assert body["versions"][0]["date"].startswith("2026-12-20T14:00:00")
    by_oid = {v["oid"]: [c["message"] for c in v["changes"]] for v in body["versions"]}
    assert by_oid[NEW] == ["Configured from console by maria on vty1"]
    assert by_oid[MID] == ["Configured from console by alex on vty0"]
    assert by_oid[OLD] == []


async def test_versions_list_moxa_changes_with_and_without_suffix(async_client, auditor_token, maker, on, repo):
    nas_id = await add_nas(maker)
    await add_syslog(maker, "192.0.2.40", utc(2026, 12, 20, 11, 58), None, "Configuration change activated")
    await add_syslog(maker, "192.0.2.40", utc(2026, 12, 20, 13, 59), None, "Configuration change activated by [WEB VLAN]")

    resp = await async_client.get(f"/config-backup/nas/{nas_id}/versions", headers=auth(auditor_token))

    assert resp.status_code == 200
    by_oid = {v["oid"]: [c["message"] for c in v["changes"]] for v in resp.json()["versions"]}
    assert by_oid[NEW] == ["Configuration change activated by [WEB VLAN]"]
    assert by_oid[MID] == ["Configuration change activated"]


async def test_versions_limit(async_client, admin_token, maker, on, repo):
    nas_id = await add_nas(maker)

    body = (await async_client.get(f"/config-backup/nas/{nas_id}/versions?limit=2", headers=auth(admin_token))).json()

    assert [v["oid"] for v in body["versions"]] == [NEW, MID]


async def test_versions_503_when_oxidized_is_not_running(async_client, admin_token, maker, on, repo):
    nas_id = await add_nas(maker)
    repo.running = False

    resp = await async_client.get(f"/config-backup/nas/{nas_id}/versions", headers=auth(admin_token))

    assert resp.status_code == 503
    assert resp.json()["detail"] == "Oxidized is not running"


async def test_versions_404_for_a_nas_without_backups(async_client, admin_token, maker, on, repo):
    async with maker() as db:
        nas = Nas(nasname="192.0.2.49", shortname="x", secret="s")
        db.add(nas)
        await db.commit()

    resp = await async_client.get(f"/config-backup/nas/{nas.id}/versions", headers=auth(admin_token))

    assert resp.status_code == 404
    assert resp.json()["detail"] == "NAS has no configuration backups"


@pytest.mark.parametrize("token", ["helpdesk_token", "readonly_token"])
async def test_history_roles(async_client, maker, on, repo, request, token):
    nas_id = await add_nas(maker)

    resp = await async_client.get(f"/config-backup/nas/{nas_id}/versions", headers=auth(request.getfixturevalue(token)))

    assert resp.status_code == 403


async def test_status_is_readable_by_auditors(async_client, auditor_token, maker, on):
    resp = await async_client.get("/config-backup/status", headers=auth(auditor_token))

    assert resp.status_code == 200


async def test_history_is_404_while_module_off(async_client, admin_token, maker, repo):
    nas_id = await add_nas(maker)

    resp = await async_client.get(f"/config-backup/nas/{nas_id}/versions", headers=auth(admin_token))

    assert resp.status_code == 404


# ── diff (S1) ─────────────────────────────────────────────────────────────────


async def test_diff_returns_side_by_side_rows(async_client, auditor_token, maker, on, repo):
    nas_id = await add_nas(maker)

    resp = await async_client.get(f"/config-backup/nas/{nas_id}/diff?from={MID}&to={NEW}", headers=auth(auditor_token))

    assert resp.status_code == 200
    body = resp.json()
    assert body["from"]["oid"] == MID
    assert body["to"]["oid"] == NEW
    assert body["added"] == 1
    assert body["removed"] == 1
    types = [r["type"] for r in body["rows"]]
    assert "delete" in types and "insert" in types
    deleted = next(r for r in body["rows"] if r["type"] == "delete")
    assert deleted["left"] == "line 0"
    assert deleted["right"] is None
    inserted = next(r for r in body["rows"] if r["type"] == "insert")
    assert inserted["right"] == "ntp server 192.0.2.1"
    skip = next(r for r in body["rows"] if r["type"] == "skip")
    assert skip["count"] > 0
    assert skip["left"] is None


async def test_diff_marks_changed_lines_as_replace(async_client, admin_token, maker, on, repo):
    nas_id = await add_nas(maker)

    body = (await async_client.get(f"/config-backup/nas/{nas_id}/diff?from={OLD}&to={MID}", headers=auth(admin_token))).json()

    replaced = [r for r in body["rows"] if r["type"] == "replace"]
    assert replaced == [{"type": "replace", "left_no": 4, "left": " description uplink",
                         "right_no": 4, "right": " description core uplink", "count": None}]


@pytest.mark.parametrize("oid", ["xyz", "a" * 41, "../etc", "HEAD", "abcdef1", "a" * 40 + "%0A"])
async def test_diff_rejects_invalid_oids(async_client, admin_token, maker, on, repo, oid):
    nas_id = await add_nas(maker)

    resp = await async_client.get(f"/config-backup/nas/{nas_id}/diff?from={oid}&to={NEW}", headers=auth(admin_token))

    assert resp.status_code == 422


async def test_diff_unknown_version_is_404(async_client, admin_token, maker, on, repo):
    nas_id = await add_nas(maker)

    resp = await async_client.get(f"/config-backup/nas/{nas_id}/diff?from={'d' * 40}&to={NEW}", headers=auth(admin_token))

    assert resp.status_code == 404
    assert resp.json()["detail"] == "Version not found"


# ── download (S2) ─────────────────────────────────────────────────────────────


async def test_download_returns_the_version_and_is_audited(async_client, auditor_token, maker, on, repo):
    nas_id = await add_nas(maker)

    resp = await async_client.get(f"/config-backup/nas/{nas_id}/versions/{MID}/download", headers=auth(auditor_token))

    assert resp.status_code == 200
    assert resp.text == V_MID
    assert resp.headers["content-type"].startswith("text/plain")
    assert resp.headers["content-disposition"] == f'attachment; filename="sw-core-20261220-120000-{MID[:8]}.cfg"'
    async with maker() as db:
        entry = (await db.execute(select(AppAuditLog).where(AppAuditLog.action == "config_download")
                                  .order_by(AppAuditLog.id.desc()))).scalars().first()
    assert entry.target_user == "192.0.2.40"
    assert json.loads(entry.new_value) == {"commit": MID}


# ── view in the panel (#318) ──────────────────────────────────────────────────


async def last_view(maker):
    async with maker() as db:
        return (await db.execute(select(AppAuditLog).where(AppAuditLog.action == "config_view")
                                 .order_by(AppAuditLog.id.desc()))).scalars().first()


async def test_view_returns_the_full_version_and_is_audited(async_client, auditor_token, maker, on, repo):
    nas_id = await add_nas(maker)

    resp = await async_client.get(f"/config-backup/nas/{nas_id}/versions/{MID}", headers=auth(auditor_token))

    assert resp.status_code == 200
    body = resp.json()
    assert body["oid"] == MID
    assert body["date"].startswith("2026-12-20T12:00:00")
    assert body["content"] == V_MID
    entry = await last_view(maker)
    assert entry.target_user == "192.0.2.40"
    assert json.loads(entry.new_value) == {"commit": MID}


@pytest.mark.parametrize("oid, code", [("HEAD", 422), ("abcdef1", 422), ("d" * 40, 404)])
async def test_view_rejects_an_unknown_version(async_client, admin_token, maker, on, repo, oid, code):
    nas_id = await add_nas(maker)

    resp = await async_client.get(f"/config-backup/nas/{nas_id}/versions/{oid}", headers=auth(admin_token))

    assert resp.status_code == code


async def test_view_503_when_oxidized_is_not_running(async_client, admin_token, maker, on, repo):
    nas_id = await add_nas(maker)
    repo.running = False

    resp = await async_client.get(f"/config-backup/nas/{nas_id}/versions/{MID}", headers=auth(admin_token))

    assert resp.status_code == 503
    assert resp.json()["detail"] == "Oxidized is not running"


@pytest.mark.parametrize("token", ["helpdesk_token", "readonly_token"])
async def test_view_roles(async_client, maker, on, repo, request, token):
    nas_id = await add_nas(maker)

    resp = await async_client.get(f"/config-backup/nas/{nas_id}/versions/{MID}",
                                  headers=auth(request.getfixturevalue(token)))

    assert resp.status_code == 403


async def test_full_diff_shows_every_line_and_is_audited(async_client, auditor_token, maker, on, repo):
    nas_id = await add_nas(maker)

    resp = await async_client.get(f"/config-backup/nas/{nas_id}/diff?from={MID}&to={NEW}&full=true",
                                  headers=auth(auditor_token))

    body = resp.json()
    assert (body["added"], body["removed"]) == (1, 1)
    assert all(r["type"] != "skip" for r in body["rows"])
    assert [r["left"] for r in body["rows"] if r["left"] is not None] == V_MID.splitlines()
    assert [r["right"] for r in body["rows"] if r["right"] is not None] == V_NEW.splitlines()
    assert json.loads((await last_view(maker)).new_value) == {"from": MID, "to": NEW}


def test_full_diff_of_equal_versions_keeps_the_text():
    rows, added, removed = config_history.diff_rows(V_OLD, V_OLD, context=None)

    assert [r["left"] for r in rows] == V_OLD.splitlines()
    assert (added, removed) == (0, 0)


# ── notifications (S3, S6) ────────────────────────────────────────────────────


async def event(client, nas_id, ev, **form):
    return await client.post("/internal/oxidized/events", data={"node": f"nas-{nas_id}", "event": ev, **form}, headers=HDR)


async def notes(maker):
    async with maker() as db:
        return (await db.execute(select(Notification).where(Notification.source == "config_backup")
                                 .order_by(Notification.id))).scalars().all()


async def test_a_stored_change_notifies_once(async_client, maker, on):
    nas_id = await add_nas(maker)

    await event(async_client, nas_id, "post_store", commitref="1f4b3f0b642d3886")
    await event(async_client, nas_id, "post_store", commitref="1f4b3f0b642d3886")

    found = await notes(maker)
    assert len(found) == 1
    assert found[0].level == "info"
    assert found[0].title == "Configuration changed: sw-core"
    assert "1f4b3f0b" in found[0].message


async def test_repeated_failures_notify_once_until_a_success(async_client, maker, on):
    nas_id = await add_nas(maker)

    for _ in range(3):
        await event(async_client, nas_id, "node_fail", err_type="Timeout::Error", err_reason="execution expired")
    assert len(await notes(maker)) == 1

    await event(async_client, nas_id, "node_success")
    await event(async_client, nas_id, "node_fail", err_type="Net::SSH::AuthenticationFailed", err_reason="backup")

    found = await notes(maker)
    assert len(found) == 2
    assert all(n.level == "error" for n in found)
    assert found[0].title == "Config backup failed: sw-core"
    assert "Timeout::Error: execution expired" in found[0].message
    assert "Net::SSH::AuthenticationFailed" in found[1].message


async def test_stale_backups_notify_once_per_last_success(maker, on):
    fresh = await add_nas(maker, "192.0.2.40", "fresh")
    stale = await add_nas(maker, "192.0.2.42", "stale")
    never = await add_nas(maker, "192.0.2.43", "never")
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    async with maker() as db:
        db.add(NasBackupStatus(nas_id=fresh, last_status="ok", last_success_at=now - datetime.timedelta(hours=1)))
        db.add(NasBackupStatus(nas_id=stale, last_status="failed", last_success_at=now - datetime.timedelta(hours=30)))
        db.add(NasBackupStatus(nas_id=never, last_status="failed"))
        await db.commit()

    async with maker() as db:
        await config_history.notify_stale(db)
    async with maker() as db:
        await config_history.notify_stale(db)

    found = await notes(maker)
    assert [n.title for n in found] == ["Config backup older than 24 h: stale"]
    assert found[0].level == "warning"
