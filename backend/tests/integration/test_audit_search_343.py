"""System Audit search: part of any field, plus a date range (#343)."""

import json
from datetime import datetime

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.models import AppAuditLog, RadPostAuth
from app.services.audit import log_audit

ADMIN = "t343-admin"
LOGIN = dict(
    username="t343-one", reply="Access-Accept", nas_ip_address="203.0.113.43", nas_identifier="t343-core-sw",
    calling_station_id="020000343434", called_station_id="t343-called", reply_message="t343 100% welcome_back",
    event_source="t343-source", node_name="t343-node", authdate=datetime(2026, 3, 10, 12, 0),
)
OTHER = dict(username="t343-two", reply="Access-Reject", nas_ip_address="198.51.100.9",
             authdate=datetime(2026, 3, 12, 12, 0))


@pytest.fixture
async def maker(test_engine):
    maker = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def wipe():
        async with maker() as db:
            await db.execute(delete(RadPostAuth).where(RadPostAuth.username.like("t343-%")))
            await db.execute(delete(AppAuditLog).where(AppAuditLog.admin_user == ADMIN))
            await db.commit()

    await wipe()
    async with maker() as db:
        db.add_all([RadPostAuth(pass_="t343-typed-secret", **LOGIN), RadPostAuth(**OTHER)])
        db.add_all([
            AppAuditLog(admin_user=ADMIN, action="UPDATE", table_affected="t343_table", target_user="t343-target",
                        old_value=json.dumps({"name": "t343 before"}),
                        new_value=json.dumps({"name": "t343 Torreón \"A\""}), timestamp=datetime(2026, 3, 10, 12, 0)),
            AppAuditLog(admin_user=ADMIN, action="t343-a_b%c", table_affected="nas", target_user=None,
                        timestamp=datetime(2026, 3, 12, 12, 0)),
            # As written before #101: the password was not hidden.
            AppAuditLog(admin_user=ADMIN, action="CREATE", table_affected="radcheck", target_user="t343-old",
                        new_value=json.dumps({"attribute": "cleartext-password", "value": "t343-hunter2"}),
                        timestamp=datetime(2026, 3, 14, 12, 0)),
        ])
        await db.commit()
    yield maker
    await wipe()


async def get(client, token, path, **params):
    return await client.get(path, headers={"Authorization": f"Bearer {token}"}, params=params)


async def logins(client, token, **params):
    resp = await get(client, token, "/audit/access", limit=100, **params)
    assert resp.status_code == 200, resp.text
    return sorted(r["username"] for r in resp.json() if r["username"].startswith("t343-"))


async def actions(client, token, **params):
    resp = await get(client, token, "/audit/admin", limit=100, **params)
    assert resp.status_code == 200, resp.text
    return [r["target_user"] or r["action"] for r in resp.json() if r["admin_user"] == ADMIN]


@pytest.mark.parametrize("text", [
    "343-ON", "0.113.43", "core-sw", "0034343", "343-called", "welcome", "343-source", "343-node", "  343-node ",
])
async def test_part_of_any_field_finds_the_login(async_client, admin_token, maker, text):
    assert await logins(async_client, admin_token, search=text) == ["t343-one"]


async def test_the_typed_password_is_not_searchable(async_client, admin_token, maker):
    assert await logins(async_client, admin_token, search="typed-secret") == []


async def test_nas_ip_matches_part_of_the_address(async_client, admin_token, maker):
    assert await logins(async_client, admin_token, nas_ip="203.0.113", search="t343") == ["t343-one"]
    assert await logins(async_client, admin_token, nas_ip="203_0", search="t343") == []


@pytest.mark.parametrize("text, found", [
    ("343-adm", ["t343-old", "t343-a_b%c", "t343-target"]),
    ("t343_tab", ["t343-target"]),
    ("343-targ", ["t343-target"]),
    ("343 before", ["t343-target"]),
    ("343 Torreón", ["t343-target"]),
    ('"A"', ["t343-target"]),
    ("a_b%c", ["t343-a_b%c"]),
    ("343_a", []),
    ("343%b", []),
])
async def test_part_of_any_field_finds_the_action(async_client, admin_token, maker, text, found):
    assert await actions(async_client, admin_token, search=text) == found


async def test_wildcards_are_plain_text_in_logins(async_client, admin_token, maker):
    assert await logins(async_client, admin_token, search="100% welcome_b") == ["t343-one"]
    assert await logins(async_client, admin_token, search="t343_one") == []


async def test_dates_limit_both_lists_and_combine_with_the_search(async_client, admin_token, maker):
    day = dict(start_date="2026-03-10T00:00:00", end_date="2026-03-11T00:00:00")
    assert await logins(async_client, admin_token, **day) == ["t343-one"]
    assert await logins(async_client, admin_token, search="t343-two", **day) == []
    assert await logins(async_client, admin_token, search="t343", start_date="2026-03-11T00:00:00") == ["t343-two"]
    assert await actions(async_client, admin_token, **day) == ["t343-target"]
    assert await actions(async_client, admin_token, search="nas", **day) == []
    # An offset is converted to UTC, as the records are stored.
    assert await actions(async_client, admin_token, start_date="2026-03-10T06:00:00-06:00",
                         end_date="2026-03-10T06:00:00-06:00") == ["t343-target"]


@pytest.mark.parametrize("path", ["/audit/access", "/audit/admin"])
async def test_dates_in_the_wrong_order_are_rejected(async_client, admin_token, path):
    resp = await get(async_client, admin_token, path, start_date="2026-03-11T00:00:00", end_date="2026-03-10T00:00:00")
    assert resp.status_code == 422


async def test_an_old_unhidden_password_cannot_be_guessed_by_searching(async_client, admin_token, maker):
    assert await actions(async_client, admin_token, search="hunter2") == []
    assert await actions(async_client, admin_token, search="t343-old") == ["t343-old"]


@pytest.mark.parametrize("attribute, stored", [("cleartext-PASSWORD", "***"), ("Session-Timeout", "t343-value")])
async def test_password_attributes_are_hidden_in_every_audit_entry(maker, attribute, stored):
    data = {"groupname": "g", "attribute": attribute, "op": ":=", "value": "t343-value"}
    async with maker() as db:
        entry = await log_audit(db, ADMIN, "UPDATE", "radgroupcheck", "g", old_value=data, new_value=data)
        row = (await db.execute(select(AppAuditLog).where(AppAuditLog.id == entry.id))).scalar_one()
    assert json.loads(row.old_value)["value"] == json.loads(row.new_value)["value"] == stored
    assert data["value"] == "t343-value"
