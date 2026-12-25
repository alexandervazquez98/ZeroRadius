"""GET /metrics: NetDevOps series, dashboard and alert rules (#281)."""

import datetime
import json
import re
import uuid
from pathlib import Path

import pytest
import yaml
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.models import (
    AutomationRun,
    ChangeRecord,
    ComplianceException,
    ComplianceResult,
    ComplianceRule,
    ComplianceViolation,
    ConfigCommit,
    Module,
    Nas,
    NasBackupStatus,
    NasCategory,
    NasLocalAccount,
    NasManagement,
    NasSecretRotation,
    NasSshHostKey,
)
from app.services import compliance, netdevops_metrics

ROOT = Path(__file__).resolve().parents[3]
MON = ROOT / "monitoring"
TOKEN = "s3cret"
MODULE_KEYS = ("device_access", "config_backup", "credential_rotation", "change_control", "compliance")
NEW_FAMILIES = {
    "zr_device_backup_stale",
    "zr_device_backup_failing",
    "zr_device_backup_last_success_timestamp_seconds",
    "zr_device_credential_last_rotation_timestamp_seconds",
    "zr_device_credential_rotation_failed",
    "zr_ssh_host_keys_pending",
    "zr_automation_runs",
    "zr_change_records",
    "zr_config_changes",
    "zr_device_compliance_drift",
    "zr_compliance_devices",
    "zr_netdevops_metrics_up",
}
HOUR = datetime.timedelta(hours=1)


def now():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def epoch(value):
    return int(value.replace(tzinfo=datetime.timezone.utc).timestamp())


@pytest.fixture
async def maker(test_engine, monkeypatch):
    monkeypatch.setenv("METRICS_TOKEN", TOKEN)
    monkeypatch.setenv("NODE_ROLE", "primary")
    m = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def wipe():
        async with m() as db:
            for model in (
                AutomationRun, ConfigCommit, ChangeRecord, NasSshHostKey, NasBackupStatus,
                NasLocalAccount, NasSecretRotation, NasManagement, Module, ComplianceException,
                ComplianceViolation, ComplianceResult, ComplianceRule,
            ):
                await db.execute(delete(model))
            await db.execute(delete(Nas).where(Nas.nasname.like("192.0.2.%")))
            await db.execute(delete(NasCategory).where(NasCategory.name == "t281"))
            await db.commit()

    await wipe()
    yield m
    await wipe()


async def enable(maker, *keys):
    async with maker() as db:
        for key in keys or MODULE_KEYS:
            db.add(Module(key=key, enabled=True, updated_by="t"))
        await db.commit()


async def add_nas(maker, host=10, shortname="sw-core", *, backup=True, success=None, failing=False):
    """A managed NAS whose last backup succeeded ``success`` ago (None: never)."""
    async with maker() as db:
        nas = Nas(nasname=f"192.0.2.{host}", shortname=shortname, secret="s", type="cisco")
        db.add(nas)
        await db.flush()
        db.add(NasManagement(nas_id=nas.id, vendor="cisco", model="ios", protocol="ssh",
                             backup_enabled=backup, updated_by="t"))
        if success is not None or failing:
            db.add(NasBackupStatus(
                nas_id=nas.id,
                last_status="failed" if failing else "ok",
                last_success_at=None if success is None else now() - success,
                failing_since=now() if failing else None,
                last_error="secret error text" if failing else None,
            ))
        await db.commit()
        return nas.id


async def add_rotation(maker, model, nas_id, state, *, error=None, rotated=None, age=datetime.timedelta()):
    async with maker() as db:
        db.add(model(nas_id=nas_id, state=state, last_error=error, last_rotated_at=rotated,
                     created_at=now() - age, updated_at=now() - age))
        await db.commit()


async def scrape(client) -> str:
    response = await client.get("/metrics", headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 200
    return response.text


def samples(text, name) -> dict[str, float]:
    """``{labels: value}`` of one family."""
    found = {}
    for line in text.splitlines():
        match = re.fullmatch(rf"{name}(?:\{{(.*)\}})? (\S+)", line)
        if match:
            found[match.group(1) or ""] = float(match.group(2))
    return found


def dev(nas_id, name="sw-core"):
    return f'nas_id="{nas_id}",nas="{name}"'


# ── config backups ────────────────────────────────────────────────────────────


async def test_never_backed_up_device_is_stale_and_has_no_timestamp(async_client, maker):
    await enable(maker)
    nas_id = await add_nas(maker)
    text = await scrape(async_client)
    assert samples(text, "zr_device_backup_stale") == {dev(nas_id): 1}
    assert samples(text, "zr_device_backup_failing") == {dev(nas_id): 0}
    assert samples(text, "zr_device_backup_last_success_timestamp_seconds") == {}


async def test_23_hours_is_fresh_and_25_hours_is_stale(async_client, maker):
    await enable(maker)
    fresh = await add_nas(maker, 10, "fresh", success=23 * HOUR)
    old = await add_nas(maker, 11, "old", success=25 * HOUR)
    text = await scrape(async_client)
    assert samples(text, "zr_device_backup_stale") == {dev(fresh, "fresh"): 0, dev(old, "old"): 1}
    stamps = samples(text, "zr_device_backup_last_success_timestamp_seconds")
    assert abs(stamps[dev(old, "old")] - epoch(now() - 25 * HOUR)) < 60


async def test_failing_backup_is_reported_without_its_error_text(async_client, maker):
    await enable(maker)
    nas_id = await add_nas(maker, success=HOUR, failing=True)
    text = await scrape(async_client)
    assert samples(text, "zr_device_backup_failing") == {dev(nas_id): 1}
    assert "secret error text" not in text


async def test_device_with_backup_disabled_has_no_backup_series(async_client, maker):
    await enable(maker)
    await add_nas(maker, backup=False, success=25 * HOUR)
    text = await scrape(async_client)
    assert samples(text, "zr_device_backup_stale") == {}
    assert samples(text, "zr_device_backup_failing") == {}
    assert samples(text, "zr_device_backup_last_success_timestamp_seconds") == {}


async def test_name_falls_back_to_the_address_and_is_escaped(async_client, maker):
    await enable(maker)
    bare = await add_nas(maker, 10, None)
    odd = await add_nas(maker, 11, 'we"ird\\a\nme')
    stale = samples(await scrape(async_client), "zr_device_backup_stale")
    assert set(stale) == {dev(bare, "192.0.2.10"), dev(odd, 'we\\"ird\\\\a\\nme')}


# ── credential rotation ───────────────────────────────────────────────────────


async def test_rotation_age_only_where_a_rotation_is_recorded(async_client, maker):
    await enable(maker)
    done = await add_nas(maker, 10, "done")
    never = await add_nas(maker, 11, "never")
    when = now() - 48 * HOUR
    await add_rotation(maker, NasLocalAccount, done, "active", rotated=when)
    await add_rotation(maker, NasSecretRotation, done, "done", rotated=when)
    await add_rotation(maker, NasLocalAccount, never, "none", error="refused")
    ages = samples(await scrape(async_client), "zr_device_credential_last_rotation_timestamp_seconds")
    assert ages == {
        f'{dev(done, "done")},target="local_account"': epoch(when),
        f'{dev(done, "done")},target="radius_secret"': epoch(when),
    }


@pytest.mark.parametrize(
    "model, state, error, age, failed",
    [
        (NasLocalAccount, "active", None, 0, 0),
        (NasLocalAccount, "active", "rejected", 0, 1),
        (NasLocalAccount, "none", "rejected", 0, 1),
        (NasLocalAccount, "failed", "no answer", 0, 1),
        (NasLocalAccount, "cleanup_pending", "old account not deleted", 0, 1),
        (NasLocalAccount, "rotating", None, 0, 0),
        (NasLocalAccount, "rotating", None, 2, 1),
        (NasSecretRotation, "done", None, 0, 0),
        (NasSecretRotation, "done", "check the saved configuration", 0, 0),
        (NasSecretRotation, "failed", "not changed", 0, 1),
        (NasSecretRotation, "reverted", "verification failed", 0, 1),
        (NasSecretRotation, "reverted", None, 0, 0),
        (NasSecretRotation, "manual", "fix by hand", 0, 1),
        (NasSecretRotation, "verifying", None, 0, 0),
        (NasSecretRotation, "verifying", None, 2, 1),
    ],
)
async def test_rotation_result(async_client, maker, model, state, error, age, failed):
    await enable(maker)
    nas_id = await add_nas(maker)
    await add_rotation(maker, model, nas_id, state, error=error, age=age * HOUR)
    target = "local_account" if model is NasLocalAccount else "radius_secret"
    text = await scrape(async_client)
    assert samples(text, "zr_device_credential_rotation_failed") == {
        f'{dev(nas_id)},target="{target}",state="{state}"': failed
    }
    assert not error or error not in text


# ── host keys, automation runs, changes ───────────────────────────────────────


async def test_pending_ssh_host_keys_are_counted(async_client, maker):
    await enable(maker)
    for host, pending in ((10, "new"), (11, None)):
        nas_id = await add_nas(maker, host)
        async with maker() as db:
            db.add(NasSshHostKey(nas_id=nas_id, address="a", key_type="t", public_key="k",
                                 fingerprint="f", accepted_at=now(), accepted_by="t",
                                 pending_public_key=pending))
            await db.commit()
    assert samples(await scrape(async_client), "zr_ssh_host_keys_pending") == {"": 1}


async def test_runs_and_changes_are_counted_with_bounded_labels(async_client, maker):
    await enable(maker)
    nas_id = await add_nas(maker)
    async with maker() as db:
        for playbook, state in (("zr_show_version", "successful"), ("zr_show_version", "successful"),
                                ("zr_radius_secret", "failed"), ("made-up", "odd")):
            db.add(AutomationRun(run_uuid=str(uuid.uuid4()), playbook=playbook, state=state,
                                 purpose="p", requested_by="someone", target_nas_ids=[nas_id],
                                 created_at=now()))
        record = ChangeRecord(type="normal", reason="r", window_start=now(), window_end=now(),
                              created_by="someone", created_at=now())
        db.add_all([record, ChangeRecord(type="emergency", reason="r", window_start=now(),
                                         window_end=now(), created_by="t", created_at=now(),
                                         cancelled_at=now())])
        await db.flush()
        for commit, change_id in (("a", record.id), ("b", None), ("c", None)):
            db.add(ConfigCommit(nas_id=nas_id, nas_name="n", commit=commit, committed_at=now(),
                                first_change_at=now(), last_change_at=now(),
                                time_source="interval", change_id=change_id))
        await db.commit()
    text = await scrape(async_client)
    assert samples(text, "zr_automation_runs") == {
        'playbook="zr_show_version",state="successful"': 2,
        'playbook="zr_radius_secret",state="failed"': 1,
        'playbook="other",state="other"': 1,
    }
    assert samples(text, "zr_change_records") == {
        'type="normal",status="active"': 1,
        'type="emergency",status="cancelled"': 1,
    }
    assert samples(text, "zr_config_changes") == {'result="registered"': 1, 'result="unregistered"': 2}
    assert "someone" not in text


# ── compliance ────────────────────────────────────────────────────────────────


async def add_checked(maker, devices):
    """One rule, and NAS checked with it: ``{shortname: (broken, age of the backup)}``.
    ``broken`` None: the last configuration is not checked yet."""
    ids = {}
    async with maker() as db:
        category = NasCategory(name="t281", criticality="standard")
        db.add(category)
        await db.flush()
        rule = ComplianceRule(category_id=category.id, name="secret rule", expect="present", match="line",
                              text="ntp server 192.0.2.99", enabled=True, updated_by="someone", updated_at=now())
        db.add(rule)
        await db.commit()
        for host, (name, (broken, age)) in enumerate(devices.items(), start=40):
            ids[name] = nas_id = await add_nas(maker, host, name, success=age)
            (await db.get(Nas, nas_id)).category_id = category.id
            if age is not None:
                (await db.get(NasBackupStatus, nas_id)).last_commit = "c" * 40
            if broken is not None:
                db.add(ComplianceResult(nas_id=nas_id, commit="c" * 40, rules_hash=compliance.rules_hash([rule]),
                                        checked_at=now(), notified=False))
            if broken:
                db.add(ComplianceViolation(nas_id=nas_id, rule_id=rule.id, since=now()))
        await db.commit()
        return ids, rule.id


async def test_compliance_per_device_and_by_status(async_client, maker):
    await enable(maker)
    await add_nas(maker, 30, "no-rules", success=HOUR)
    ids, rule_id = await add_checked(maker, {
        "bad": (True, HOUR), "bad-old": (True, 25 * HOUR), "good": (False, HOUR),
        "good-old": (False, 25 * HOUR), "unchecked": (None, HOUR), "never": (None, None),
    })
    text = await scrape(async_client)
    # Unknown for the last two: no series instead of a wrong 0.
    assert samples(text, "zr_device_compliance_drift") == {
        dev(ids["bad"], "bad"): 1, dev(ids["bad-old"], "bad-old"): 1,
        dev(ids["good"], "good"): 0, dev(ids["good-old"], "good-old"): 0,
    }
    assert samples(text, "zr_compliance_devices") == {
        'status="drift"': 2, 'status="outdated"': 1, 'status="no_data"': 1,
        'status="pending"': 1, 'status="compliant"': 1,
    }
    for hidden in ("secret rule", "192.0.2.99", "someone"):
        assert hidden not in text

    async with maker() as db:
        db.add(ComplianceException(nas_id=ids["bad"], rule_id=rule_id, reason="r", created_by="t",
                                   created_at=now(), expires_at=now() + HOUR))
        await db.commit()
    drift = samples(await scrape(async_client), "zr_device_compliance_drift")
    assert (drift[dev(ids["bad"], "bad")], drift[dev(ids["bad-old"], "bad-old")]) == (0, 1)


# ── modules, replica, failures ────────────────────────────────────────────────


async def populate(maker):
    nas_id = await add_nas(maker, failing=True)
    await add_rotation(maker, NasLocalAccount, nas_id, "failed", error="x", rotated=now())
    return nas_id


async def test_modules_off_export_no_netdevops_series(async_client, maker):
    await populate(maker)
    text = await scrape(async_client)
    for name in NEW_FAMILIES:
        assert samples(text, name) == {}, name


@pytest.mark.parametrize(
    "module, families",
    [
        ("device_access", {"zr_ssh_host_keys_pending"}),
        ("config_backup", {"zr_device_backup_stale", "zr_device_backup_failing"}),
        ("credential_rotation", {"zr_device_credential_rotation_failed",
                                 "zr_device_credential_last_rotation_timestamp_seconds"}),
        ("compliance", {"zr_compliance_devices"}),
    ],
)
async def test_each_module_exports_only_its_own_series(async_client, maker, module, families):
    await enable(maker, module)
    await populate(maker)
    text = await scrape(async_client)
    present = {n for n in NEW_FAMILIES if samples(text, n)}
    assert present == families | {"zr_netdevops_metrics_up"}


async def test_replica_exports_no_netdevops_series(async_client, maker, monkeypatch):
    monkeypatch.setenv("NODE_ROLE", "replica")
    await enable(maker)
    await populate(maker)
    text = await scrape(async_client)
    for name in NEW_FAMILIES:
        assert samples(text, name) == {}, name
    assert "zr_backup_recorded" in text


async def test_a_failed_query_keeps_every_other_series(async_client, maker, monkeypatch):
    async def broken(db):
        raise RuntimeError("database detail")

    await enable(maker)
    nas_id = await populate(maker)
    monkeypatch.setitem(netdevops_metrics.SECTIONS, "config_backup", ("config_backup", broken))
    text = await scrape(async_client)
    assert samples(text, "zr_backup_recorded") != {}
    assert "# TYPE zr_node_heartbeat_age_seconds gauge" in text
    assert samples(text, "zr_device_backup_stale") == {}
    assert samples(text, "zr_device_credential_rotation_failed")
    up = samples(text, "zr_netdevops_metrics_up")
    assert up['section="config_backup"'] == 0
    assert up['section="credential_rotation"'] == 1
    assert "database detail" not in text
    assert str(nas_id) in text


async def test_unreadable_module_state_keeps_the_old_metrics(async_client, maker, monkeypatch):
    async def broken(db):
        raise RuntimeError("boom")

    monkeypatch.setattr(netdevops_metrics, "enabled_keys", broken)
    text = await scrape(async_client)
    assert samples(text, "zr_backup_recorded") != {}
    assert samples(text, "zr_netdevops_metrics_up") == {'section="modules"': 0}


# ── dashboard and rules ───────────────────────────────────────────────────────


def _rules():
    groups = yaml.safe_load((MON / "prometheus/rules/zeroradius.yml").read_text())["groups"]
    return {r["alert"]: r for g in groups for r in g["rules"]}


def _dashboard():
    return json.loads((MON / "grafana/dashboards/netdevops.json").read_text())


async def test_every_series_used_by_rules_and_dashboard_is_exported(async_client, maker):
    await enable(maker)
    nas_id = await add_nas(maker, success=HOUR)
    await add_rotation(maker, NasLocalAccount, nas_id, "active", rotated=now())
    async with maker() as db:
        db.add(AutomationRun(run_uuid=str(uuid.uuid4()), playbook="zr_show_version", state="failed",
                             purpose="p", requested_by="t", target_nas_ids=[nas_id], created_at=now()))
        db.add(ChangeRecord(type="normal", reason="r", window_start=now(), window_end=now(),
                            created_by="t", created_at=now()))
        await db.commit()
    await add_checked(maker, {"bad": (True, HOUR)})
    text = await scrape(async_client)
    used = [r["expr"] for r in _rules().values()]
    used += [t["expr"] for p in _dashboard()["panels"] for t in p["targets"]]
    netdevops = {n for e in used for n in re.findall(r"\bzr_\w+", e)} & NEW_FAMILIES
    assert netdevops == NEW_FAMILIES
    for name in netdevops:
        assert samples(text, name), name


def test_netdevops_alerts_name_the_device():
    rules = _rules()
    backup = rules["DeviceBackupStale"]
    assert backup["expr"] == "zr_device_backup_stale == 1"
    rotation = rules["CredentialRotationFailed"]
    assert rotation["expr"] == "zr_device_credential_rotation_failed == 1"
    drift = rules["DeviceNotCompliant"]
    assert drift["expr"] == "zr_device_compliance_drift == 1"
    # The series is missing while a new backup waits for its check.
    assert drift["keep_firing_for"] == "5m"
    for rule in (backup, rotation, drift):
        assert "$labels.nas }}" in rule["annotations"]["summary"]
        assert "$labels.nas_id }}" in rule["annotations"]["description"]
    assert rules["NetDevOpsMetricsFailed"]["expr"] == "zr_netdevops_metrics_up == 0"


def test_dashboard_tables_show_the_age_as_time_and_leave_the_nas_id_alone():
    tables = [p for p in _dashboard()["panels"] if p["type"] == "table"]
    ages = [p for p in tables if "time() -" in p["targets"][0]["expr"]]
    assert len(ages) == 2
    for panel in tables:
        # A default unit would also apply to nas_id ("7 s").
        assert "unit" not in panel["fieldConfig"]["defaults"]
        organize = panel["transformations"][0]["options"]
        if panel in ages:
            assert organize["renameByName"]["Value"] == "Age"
            assert panel["fieldConfig"]["overrides"] == [
                {"matcher": {"id": "byName", "options": "Age"}, "properties": [{"id": "unit", "value": "s"}]}
            ]
        else:
            assert organize["excludeByName"]["Value"]


def test_dashboard_counters_turn_red_from_one():
    stats = [p for p in _dashboard()["panels"] if p["type"] == "stat"]
    assert len(stats) == 5
    for panel in stats:
        steps = panel["fieldConfig"]["defaults"]["thresholds"]["steps"]
        assert [(s["color"], s["value"]) for s in steps] == [("green", None), ("red", 1)]
