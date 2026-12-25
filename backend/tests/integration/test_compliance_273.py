"""Compliance: rules per NAS category and the devices that break them (#273)."""

from __future__ import annotations

import datetime

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.models import (
    AppAuditLog,
    ComplianceDaily,
    ComplianceException,
    ComplianceResult,
    ComplianceRule,
    ComplianceViolation,
    Module,
    Nas,
    NasBackupStatus,
    NasCategory,
    NasManagement,
    Notification,
)
from app.services import compliance, config_history

NOW = datetime.datetime(2026, 12, 23, 12, 0)
HOUR = datetime.timedelta(hours=1)
C1, C2 = "b" * 40, "c" * 40
GOOD = "! Cisco IOS\nhostname sw\nntp server 192.0.2.1\ninterface Gi1\n  no shutdown\n"
BAD = "! Cisco IOS\nhostname sw\nip http server\n"
MODELS = (ComplianceException, ComplianceViolation, ComplianceResult, ComplianceDaily, ComplianceRule, NasBackupStatus, NasManagement, Module)


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


class FakeRepo:
    def __init__(self):
        self.configs, self.reads, self.running = {}, [], True

    def show(self, node, oid):
        if not self.running:
            raise config_history.OxidizedNotRunning()
        self.reads.append((node, oid))
        if (node, oid) not in self.configs:
            raise config_history.VersionNotFound(oid)
        return self.configs[node, oid]


@pytest.fixture
def repo(monkeypatch):
    fake = FakeRepo()
    monkeypatch.setattr(config_history, "repo", fake)
    return fake


@pytest.fixture
async def maker(test_engine):
    m = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def wipe():
        async with m() as db:
            for model in MODELS:
                await db.execute(delete(model))
            await db.execute(delete(Notification).where(Notification.source == "compliance"))
            await db.execute(delete(Nas).where(Nas.nasname.like("192.0.2.%")))
            await db.execute(delete(NasCategory).where(NasCategory.name.like("t273-%")))
            await db.commit()

    await wipe()
    async with m() as db:
        db.add_all(Module(key=k, enabled=True, updated_by="t") for k in ("device_access", "config_backup", "compliance"))
        await db.commit()
    yield m
    await wipe()


@pytest.fixture
async def category(maker) -> int:
    async with maker() as db:
        row = NasCategory(name="t273-switch", criticality="standard")
        db.add(row)
        await db.commit()
        return row.id


async def add_nas(maker, repo, category, n=1, config=GOOD, *, model="ios", age=HOUR, commit=C1, backup=True) -> int:
    async with maker() as db:
        nas = Nas(nasname=f"192.0.2.{n}", shortname=f"sw-{n}", secret="s", type="cisco", category_id=category)
        db.add(nas)
        await db.flush()
        db.add(NasManagement(nas_id=nas.id, vendor="v", model=model, protocol="ssh", backup_enabled=backup, updated_by="t"))
        if commit:
            db.add(NasBackupStatus(nas_id=nas.id, last_status="ok", last_commit=commit, last_success_at=NOW - age))
            repo.configs[f"nas-{nas.id}", commit] = config
        await db.commit()
        return nas.id


async def add_rule(maker, category, text="ntp server 192.0.2.1", expect="present", match="line", model=None, **kw) -> int:
    async with maker() as db:
        rule = ComplianceRule(
            category_id=category, model=model, name=kw.pop("name", text), expect=expect, match=match, text=text,
            enabled=kw.pop("enabled", True), updated_by="t", updated_at=NOW,
        )
        db.add(rule)
        await db.commit()
        return rule.id


async def states(maker, now=NOW) -> dict[str, tuple[str, list]]:
    async with maker() as db:
        return {
            d.nas.shortname: (d.status, sorted((v.rule_id, v.line) for v in d.violations))
            for d in await compliance.load_devices(db, now)
        }


async def notices(maker) -> list[Notification]:
    async with maker() as db:
        rows = await db.execute(select(Notification).where(Notification.source == "compliance").order_by(Notification.id))
        return list(rows.scalars())


async def new_backup(maker, repo, nas_id, commit, config, when=NOW):
    async with maker() as db:
        status = await db.get(NasBackupStatus, nas_id)
        status.last_commit, status.last_success_at = commit, when
        await db.commit()
    repo.configs[f"nas-{nas_id}", commit] = config


def rule(text, match="pattern", expect="present"):
    return ComplianceRule(id=1, text=text, match=match, expect=expect)


# ── rules ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "text,line,expected",
    [
        ("ntp server *", "ntp server 192.0.2.1", True),
        ("ntp server *", "no ntp server 192.0.2.1", False),
        ("*ntp server*", "no ntp server 192.0.2.1", True),
        ("logging * vrf *", "logging host 192.0.2.1 vrf mgmt", True),
        ("logging * vrf *", "logging host 192.0.2.1", False),
        ("a*a", "a", False),  # one letter cannot be both ends
        ("a*b*b", "ab", False),
        ("ntp server 192.0.2.1", "ntp server 192.0.2.10", False),
        ("ip (a|b)*", "ip (a|b) x", True),  # nothing but * is special
    ],
)
def test_pattern(text, line, expected):
    assert compliance.matches(rule(text), line) is expected


def test_a_star_is_literal_in_an_exact_line():
    assert not compliance.matches(rule("ntp server *", match="line"), "ntp server 192.0.2.1")


def test_a_pattern_is_fast_on_a_hostile_line():
    assert not compliance.matches(rule("*a" * 100 + "*b"), "a" * 100_000)


def test_indentation_and_windows_line_ends_are_ignored():
    assert compliance.check([rule("no shutdown", match="line")], "interface Gi1\r\n   no shutdown\r\n") == {}


# ── evaluation ────────────────────────────────────────────────────────────────


async def test_each_broken_rule_is_reported(maker, repo, category):
    required = await add_rule(maker, category)
    pattern = await add_rule(maker, category, "ntp server *", match="pattern")
    forbidden = await add_rule(maker, category, "ip http server", expect="absent")
    await add_nas(maker, repo, category, 1, GOOD)
    await add_nas(maker, repo, category, 2, BAD)

    assert await compliance.evaluate(maker, NOW) == 2
    assert await states(maker) == {
        "sw-1": ("compliant", []),
        "sw-2": ("drift", [(required, None), (pattern, None), (forbidden, "ip http server")]),
    }


async def test_rules_apply_by_category_and_model(maker, repo, category):
    await add_rule(maker, category, model="ios")
    await add_rule(maker, category, "off", enabled=False)
    await add_nas(maker, repo, category, 1, BAD)
    await add_nas(maker, repo, category, 2, BAD, model="moxa")
    await add_nas(maker, repo, None, 3, BAD)
    await compliance.evaluate(maker, NOW)
    assert {name: status for name, (status, _) in (await states(maker)).items()} == {"sw-1": "drift"}


async def test_only_what_changed_is_read_again(maker, repo, category):
    rule_id = await add_rule(maker, category)
    nas_id = await add_nas(maker, repo, category)
    await compliance.evaluate(maker, NOW)
    assert await compliance.evaluate(maker, NOW) == 0
    assert len(repo.reads) == 1

    await new_backup(maker, repo, nas_id, C2, BAD)
    assert (await states(maker))["sw-1"][0] == "pending"
    await compliance.evaluate(maker, NOW)
    assert (await states(maker))["sw-1"] == ("drift", [(rule_id, None)])

    async with maker() as db:
        (await db.get(ComplianceRule, rule_id)).text = "hostname sw"
        await db.commit()
    assert (await states(maker))["sw-1"][0] == "pending"
    await compliance.evaluate(maker, NOW)
    assert (await states(maker))["sw-1"] == ("compliant", [])


async def test_no_backup_or_an_old_one_never_complies(maker, repo, category):
    await add_rule(maker, category)
    await add_nas(maker, repo, category, 1, age=25 * HOUR)
    await add_nas(maker, repo, category, 2, commit=None)
    await add_nas(maker, repo, category, 3, backup=False)
    await add_nas(maker, repo, category, 4, BAD, age=25 * HOUR)
    await compliance.evaluate(maker, NOW)
    assert {k: v[0] for k, v in (await states(maker)).items()} == {
        "sw-1": "outdated", "sw-2": "no_data", "sw-3": "no_data", "sw-4": "drift",
    }


async def test_waits_while_oxidized_is_stopped(maker, repo, category):
    await add_rule(maker, category)
    await add_nas(maker, repo, category)
    repo.running = False
    assert await compliance.evaluate(maker, NOW) == 0
    assert (await states(maker))["sw-1"][0] == "pending"
    repo.running = True
    assert await compliance.evaluate(maker, NOW) == 1


async def test_a_missing_version_does_not_stop_the_others(maker, repo, category):
    await add_rule(maker, category)
    gone = await add_nas(maker, repo, category, 1)
    del repo.configs[f"nas-{gone}", C1]
    await add_nas(maker, repo, category, 2)
    assert await compliance.evaluate(maker, NOW) == 1
    assert {k: v[0] for k, v in (await states(maker)).items()} == {"sw-1": "pending", "sw-2": "compliant"}


async def test_results_without_rules_are_removed(maker, repo, category):
    rule_id = await add_rule(maker, category)
    await add_nas(maker, repo, category, config=BAD)
    await compliance.evaluate(maker, NOW)
    async with maker() as db:
        (await db.get(ComplianceRule, rule_id)).enabled = False
        await db.commit()
    await compliance.evaluate(maker, NOW)
    async with maker() as db:
        assert (await db.execute(select(ComplianceResult))).first() is None
        assert (await db.execute(select(ComplianceViolation))).first() is None


# ── notifications ─────────────────────────────────────────────────────────────


async def test_one_notification_when_a_device_stops_complying(maker, repo, category):
    await add_rule(maker, category)
    nas_id = await add_nas(maker, repo, category)
    await compliance.evaluate(maker, NOW)
    assert await notices(maker) == []

    await new_backup(maker, repo, nas_id, C2, BAD)
    await compliance.evaluate(maker, NOW + HOUR)
    (first,) = await notices(maker)
    assert (first.level, first.title) == ("warning", "Device does not comply: sw-1")
    assert first.message == "sw-1 (192.0.2.1) breaks 1 rule of t273-switch."

    # Still drifted with another configuration and the next day: no more.
    await new_backup(maker, repo, nas_id, "d" * 40, BAD + "x\n", NOW + 2 * HOUR)
    await compliance.evaluate(maker, NOW + 2 * HOUR)
    await compliance.evaluate(maker, NOW + 26 * HOUR)
    assert len(await notices(maker)) == 1

    # It complies and stops again: a new one.
    await new_backup(maker, repo, nas_id, C1, GOOD, NOW + 27 * HOUR)
    await compliance.evaluate(maker, NOW + 27 * HOUR)
    await new_backup(maker, repo, nas_id, C2, BAD, NOW + 28 * HOUR)
    await compliance.evaluate(maker, NOW + 28 * HOUR)
    assert len(await notices(maker)) == 2


async def test_every_device_has_its_own_notification(maker, repo, category):
    await add_rule(maker, category)
    for n in range(1, 8):
        await add_nas(maker, repo, category, n, BAD)
    await compliance.evaluate(maker, NOW)
    titles = [n.title for n in await notices(maker)]
    assert sorted(titles) == [f"Device does not comply: sw-{n}" for n in range(1, 8)]


async def test_another_broken_rule_on_a_drifted_device_is_notified(maker, repo, category):
    await add_rule(maker, category)
    await add_nas(maker, repo, category, 1, BAD)
    await compliance.evaluate(maker, NOW)
    await add_rule(maker, category, name="another", text="service that-is-missing")
    await compliance.evaluate(maker, NOW + HOUR)
    await compliance.evaluate(maker, NOW + 2 * HOUR)
    messages = sorted(n.message for n in await notices(maker))
    assert messages == [
        "sw-1 (192.0.2.1) breaks 1 rule of t273-switch.",
        "sw-1 (192.0.2.1) breaks 2 rules of t273-switch.",
    ]


async def test_an_ended_exception_is_notified_on_a_device_that_breaks_another_rule(maker, repo, category):
    accepted = await add_rule(maker, category)
    nas_id = await add_nas(maker, repo, category, 1, BAD)
    await compliance.evaluate(maker, NOW)
    await accept(maker, nas_id, accepted, NOW + 2 * HOUR)
    await add_rule(maker, category, name="another", text="service that-is-missing")
    await compliance.evaluate(maker, NOW + HOUR)
    before = len(await notices(maker))

    # Its end adds one warning, once.
    await compliance.evaluate(maker, NOW + 3 * HOUR)
    await compliance.evaluate(maker, NOW + 4 * HOUR)
    after = await notices(maker)
    assert len(after) == before + 1
    assert after[-1].message == "sw-1 (192.0.2.1) breaks 2 rules of t273-switch."


# ── exceptions ────────────────────────────────────────────────────────────────


async def accept(maker, nas_id, rule_id, until):
    async with maker() as db:
        await db.merge(ComplianceException(nas_id=nas_id, rule_id=rule_id, reason="r", expires_at=until,
                                           created_by="t", created_at=NOW))
        await db.commit()


async def test_an_accepted_deviation_complies_until_it_ends(maker, repo, category):
    rule_id = await add_rule(maker, category)
    nas_id = await add_nas(maker, repo, category, config=BAD)
    await compliance.evaluate(maker, NOW)
    assert len(await notices(maker)) == 1
    await accept(maker, nas_id, rule_id, NOW + 2 * HOUR)
    assert (await states(maker, NOW + HOUR))["sw-1"] == ("compliant", [(rule_id, None)])
    await compliance.evaluate(maker, NOW + HOUR)
    assert len(await notices(maker)) == 1

    assert (await states(maker, NOW + 2 * HOUR))["sw-1"][0] == "drift"
    # Nothing is read again, and it is notified once.
    assert await compliance.evaluate(maker, NOW + 2 * HOUR) == 0
    await compliance.evaluate(maker, NOW + 3 * HOUR)
    assert len(await notices(maker)) == 2


async def test_an_exception_covers_only_its_rule_and_device(maker, repo, category):
    first = await add_rule(maker, category)
    await add_rule(maker, category, "banner x")
    nas_id = await add_nas(maker, repo, category, 1, BAD)
    await add_nas(maker, repo, category, 2, BAD)
    await accept(maker, nas_id, first, NOW + HOUR)
    await compliance.evaluate(maker, NOW)
    assert {k: v[0] for k, v in (await states(maker)).items()} == {"sw-1": "drift", "sw-2": "drift"}
    messages = [n.message for n in await notices(maker)]
    assert "breaks 1 rule of" in messages[0] and "breaks 2 rules of" in messages[1]


async def test_an_accepted_device_with_an_old_backup_is_outdated(maker, repo, category):
    rule_id = await add_rule(maker, category)
    nas_id = await add_nas(maker, repo, category, config=BAD, age=25 * HOUR)
    await accept(maker, nas_id, rule_id, NOW + HOUR)
    await compliance.evaluate(maker, NOW)
    assert (await states(maker))["sw-1"][0] == "outdated"


async def test_exception_api(async_client, admin_token, auditor_token, maker, repo, category):
    rule_id = await add_rule(maker, category, name="NTP server")
    nas_id = await add_nas(maker, repo, category, config=BAD)
    await compliance.evaluate(maker)
    path, headers = f"/compliance/exceptions/{nas_id}/{rule_id}", auth(admin_token)
    end = (datetime.datetime.now(datetime.timezone.utc) + 24 * HOUR).replace(microsecond=0)
    good = {"reason": " Lab switch ", "expires_at": end.isoformat()}

    assert (await async_client.put(path, json=good, headers=auth(auditor_token))).status_code == 403
    assert (await async_client.delete(path, headers=auth(auditor_token))).status_code == 403
    for wrong in ({**good, "reason": " "}, {**good, "expires_at": "2020-01-01T00:00:00Z"}, {"reason": "x"}):
        assert (await async_client.put(path, json=wrong, headers=headers)).status_code == 422
    assert (await async_client.put(f"/compliance/exceptions/{nas_id}/999999", json=good, headers=headers)).status_code == 404

    saved = await async_client.put(path, json=good, headers=headers)
    assert saved.status_code == 200, saved.text
    assert (saved.json()["reason"], saved.json()["expires_at"]) == ("Lab switch", end.replace(tzinfo=None).isoformat())
    assert (await async_client.put(path, json={**good, "reason": "Other"}, headers=headers)).status_code == 200

    (device,) = (await async_client.get("/compliance/devices", headers=headers)).json()["items"]
    assert device["status"] != "drift"
    assert device["violations"][0]["exception"]["reason"] == "Other"

    assert (await async_client.delete(path, headers=headers)).status_code == 204
    assert (await async_client.delete(path, headers=headers)).status_code == 404
    (device,) = (await async_client.get("/compliance/devices", headers=headers)).json()["items"]
    assert (device["status"], device["violations"][0]["exception"]) == ("drift", None)
    async with maker() as db:
        rows = (await db.execute(
            select(AppAuditLog).where(AppAuditLog.table_affected == "compliance_exceptions").order_by(AppAuditLog.id)
        )).scalars().all()
    assert [(r.action, r.target_user) for r in rows[-3:]] == [
        ("compliance_exception_set", "sw-1"), ("compliance_exception_set", "sw-1"), ("compliance_exception_end", "sw-1")]
    assert '"Lab switch"' in rows[-2].old_value and '"Other"' in rows[-2].new_value


@pytest.mark.parametrize("change,kept", [({"name": "Renamed"}, True), ({"text": "ntp server 192.0.2.9"}, False)])
async def test_an_exception_ends_when_the_rule_asks_for_something_else(
    async_client, admin_token, maker, repo, category, change, kept
):
    rule_id = await add_rule(maker, category)
    nas_id = await add_nas(maker, repo, category, config=BAD)
    await accept(maker, nas_id, rule_id, NOW + HOUR)
    data = {**body(category), "model": None, "text": "ntp server 192.0.2.1", **change}
    assert (await async_client.put(f"/compliance/rules/{rule_id}", json=data, headers=auth(admin_token))).status_code == 200
    async with maker() as db:
        assert (await db.get(ComplianceException, (nas_id, rule_id)) is not None) is kept


# ── report ────────────────────────────────────────────────────────────────────


async def test_weekly_report_keeps_the_last_counts_of_each_week(maker, repo, category):
    await add_rule(maker, category)
    nas_id = await add_nas(maker, repo, category, 1, BAD)
    await add_nas(maker, repo, category, 2, commit=None)
    monday = datetime.datetime(2026, 12, 14, 9, 0)
    await compliance.evaluate(maker, monday)
    await new_backup(maker, repo, nas_id, C2, GOOD, NOW)
    await compliance.evaluate(maker, NOW)
    async with maker() as db:
        report = await compliance.weekly_report(db, 3, NOW)
    assert [(str(w["week_start"]), w["compliant"], w["drift"], w["unknown"], w["percent"]) for w in report] == [
        ("2026-12-21", 1, 0, 1, 50.0), ("2026-12-14", 0, 1, 1, 0.0), ("2026-12-07", 0, 0, 0, None),
    ]


# ── API ───────────────────────────────────────────────────────────────────────


def body(category, **kw):
    return {"category_id": category, "name": "NTP", "expect": "present", "match": "line",
            "text": "  ntp server 192.0.2.1 ", "model": " IOS ", **kw}


async def test_rule_lifecycle_is_audited(async_client, admin_token, maker, category):
    created = await async_client.post("/compliance/rules", json=body(category), headers=auth(admin_token))
    assert created.status_code == 201, created.text
    rule = created.json()
    assert (rule["text"], rule["model"], rule["enabled"], rule["category_name"]) == (
        "ntp server 192.0.2.1", "ios", True, "t273-switch")
    changed = await async_client.put(
        f"/compliance/rules/{rule['id']}", json=body(category, enabled=False), headers=auth(admin_token))
    assert changed.json()["enabled"] is False
    listed = (await async_client.get("/compliance/rules", headers=auth(admin_token))).json()
    assert listed == [changed.json()]
    assert (await async_client.delete(f"/compliance/rules/{rule['id']}", headers=auth(admin_token))).status_code == 204
    assert (await async_client.get("/compliance/rules", headers=auth(admin_token))).json() == []
    for call in (async_client.delete(f"/compliance/rules/{rule['id']}", headers=auth(admin_token)),
                 async_client.put(f"/compliance/rules/{rule['id']}", json=body(category), headers=auth(admin_token))):
        assert (await call).status_code == 404
    async with maker() as db:
        actions = (await db.execute(
            select(AppAuditLog.action).where(AppAuditLog.table_affected == "compliance_rules").order_by(AppAuditLog.id)
        )).scalars().all()
    assert actions[-3:] == ["compliance_rule_create", "compliance_rule_update", "compliance_rule_delete"]


@pytest.mark.parametrize("change", [
    {"name": " "}, {"text": " "}, {"text": "a\nb"}, {"text": "x" * 256}, {"match": "pattern", "text": "* *"},
    {"expect": "maybe"}, {"category_id": 999999},
])
async def test_invalid_rule(async_client, admin_token, maker, category, change):
    resp = await async_client.post("/compliance/rules", json=body(category, **change), headers=auth(admin_token))
    assert resp.status_code == 422


async def test_devices_filter_and_counts(async_client, admin_token, maker, repo, category):
    rule_id = await add_rule(maker, category, name="NTP server")
    await add_nas(maker, repo, category, 1, GOOD)
    await add_nas(maker, repo, category, 2, BAD)
    # The API uses the real clock.
    async with maker() as db:
        for status in (await db.execute(select(NasBackupStatus))).scalars():
            status.last_success_at = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        await db.commit()
    await compliance.evaluate(maker)

    async def get(**params):
        resp = await async_client.get("/compliance/devices", params=params, headers=auth(admin_token))
        assert resp.status_code == 200, resp.text
        return resp.json()

    page = await get()
    assert [(d["shortname"], d["status"]) for d in page["items"]] == [("sw-2", "drift"), ("sw-1", "compliant")]
    assert page["counts"] == {"drift": 1, "outdated": 0, "no_data": 0, "pending": 0, "compliant": 1}
    (violation,) = page["items"][0]["violations"]
    assert (violation["rule_id"], violation["name"], violation["expect"], violation["line"]) == (
        rule_id, "NTP server", "present", None)
    assert [d["shortname"] for d in (await get(status="compliant"))["items"]] == ["sw-1"]
    assert (await get(status="compliant"))["counts"]["drift"] == 1
    assert [d["shortname"] for d in (await get(q="NTP"))["items"]] == ["sw-2"]
    assert (await get(category_id=999999))["total"] == 0
    second = await get(skip=1, limit=1)
    assert ([d["shortname"] for d in second["items"]], second["total"]) == (["sw-1"], 2)
    report = await async_client.get("/compliance/report", params={"weeks": 1}, headers=auth(admin_token))
    assert report.json()["weeks"][0]["percent"] == 50.0


async def test_auditors_read_and_others_do_not(async_client, auditor_token, helpdesk_token, maker, category):
    for path in ("rules", "devices", "report"):
        assert (await async_client.get(f"/compliance/{path}", headers=auth(auditor_token))).status_code == 200
        assert (await async_client.get(f"/compliance/{path}", headers=auth(helpdesk_token))).status_code == 403
    rule_id = await add_rule(maker, category)
    assert (await async_client.post("/compliance/rules", json=body(category), headers=auth(auditor_token))).status_code == 403
    assert (await async_client.put(f"/compliance/rules/{rule_id}", json=body(category), headers=auth(auditor_token))).status_code == 403
    assert (await async_client.delete(f"/compliance/rules/{rule_id}", headers=auth(auditor_token))).status_code == 403


async def test_module_off_is_404_and_needs_config_backup(async_client, superadmin_token, maker):
    async with maker() as db:
        await db.execute(delete(Module))
        await db.commit()
    assert (await async_client.get("/compliance/rules", headers=auth(superadmin_token))).status_code == 404
    resp = await async_client.put("/modules/compliance", json={"enabled": True}, headers=auth(superadmin_token))
    assert (resp.status_code, resp.json()["detail"]) == (409, "Enable Config backup first")
