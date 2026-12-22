"""Access policies follow their RADIUS user when it is renamed or deleted (#326)."""

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.models import AccessPolicyAssignment, AppAuditLog, RadCheck

OLD, NEW = "pol-326-old", "pol-326-new"


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def maker(test_engine):
    m = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def wipe():
        async with m() as db:
            for model in (AccessPolicyAssignment, RadCheck):
                await db.execute(delete(model).where(model.username.like("pol-326%")))
            await db.execute(delete(AppAuditLog).where(AppAuditLog.target_user.like("pol-326%")))
            await db.commit()

    await wipe()
    yield m
    await wipe()


async def add_user(maker, username=OLD, attribute="Cleartext-Password", value="Pass-326-aa") -> int:
    async with maker() as db:
        row = RadCheck(username=username, attribute=attribute, op=":=", value=value)
        db.add(row)
        await db.commit()
        return row.id


async def add_policy(maker, username=OLD, nas_ip="192.0.2.1", active=1) -> int:
    async with maker() as db:
        row = AccessPolicyAssignment(username=username, nas_ip=nas_ip, radius_group="grp-326", is_active=active)
        db.add(row)
        await db.commit()
        return row.id


async def policies(maker) -> dict:
    async with maker() as db:
        rows = await db.execute(select(AccessPolicyAssignment).where(AccessPolicyAssignment.username.like("pol-326%")))
        out = {}
        for r in rows.scalars():
            assert r.target_key == r.compute_target_key()  # the unique key follows the name
            out[r.id] = r.username
        return out


async def audits(maker, action) -> list:
    async with maker() as db:
        rows = await db.execute(select(AppAuditLog).where(
            AppAuditLog.table_affected == "access_policy_assignments", AppAuditLog.action.like(f"%{action}"),
            AppAuditLog.target_user.like("pol-326%")))
        return rows.scalars().all()


async def rename(client, token, row_id, to=NEW):
    return await client.put(f"/users/check/{row_id}", json={"username": to}, headers=auth(token))


async def test_rename_moves_every_policy_and_audits_each(async_client, admin_token, maker):
    row = await add_user(maker)
    a, b = await add_policy(maker), await add_policy(maker, nas_ip="192.0.2.2", active=0)

    resp = await rename(async_client, admin_token, row)

    assert resp.status_code == 200, resp.text
    assert resp.json()["moved_policies"] == 2
    assert await policies(maker) == {a: NEW, b: NEW}
    entries = await audits(maker, "RENAME_USER")
    assert len(entries) == 2
    assert all(OLD in str(e.old_value) and NEW in str(e.new_value) for e in entries)


async def test_rename_of_the_password_moves_them_when_another_attribute_stays(async_client, admin_token, maker):
    row = await add_user(maker)
    await add_user(maker, attribute="Expiration", value="01 Jan 2030")
    a = await add_policy(maker)
    assert (await rename(async_client, admin_token, row)).status_code == 200
    assert await policies(maker) == {a: NEW}


async def test_rename_of_another_attribute_leaves_them_with_the_password(async_client, admin_token, maker):
    await add_user(maker)
    extra = await add_user(maker, attribute="Expiration", value="01 Jan 2030")
    a = await add_policy(maker)
    resp = await rename(async_client, admin_token, extra)
    assert resp.status_code == 200
    assert resp.json()["moved_policies"] is None
    assert await policies(maker) == {a: OLD}


@pytest.mark.parametrize("taken_by", ["user", "policy"])
async def test_rename_never_gives_the_policies_to_another_user(async_client, admin_token, maker, taken_by):
    row = await add_user(maker)
    a = await add_policy(maker)
    if taken_by == "user":
        await add_user(maker, username=NEW)
    else:
        await add_policy(maker, username=NEW, nas_ip="192.0.2.9")
    before = await policies(maker)

    resp = await rename(async_client, admin_token, row)

    assert resp.status_code == 409
    assert NEW in resp.json()["detail"]
    assert await policies(maker) == before and before[a] == OLD
    async with maker() as db:
        assert (await db.get(RadCheck, row)).username == OLD


async def test_an_edit_that_keeps_the_name_leaves_the_policies(async_client, admin_token, maker):
    row = await add_user(maker)
    a = await add_policy(maker)
    resp = await async_client.put(f"/users/check/{row}", json={"username": OLD, "op": ":="}, headers=auth(admin_token))
    assert resp.status_code == 200
    assert await policies(maker) == {a: OLD}
    assert await audits(maker, "RENAME_USER") == []


async def test_a_user_without_policies_is_still_renamed_to_an_existing_name(async_client, admin_token, maker):
    row = await add_user(maker, attribute="Expiration", value="01 Jan 2030")
    await add_user(maker, username=NEW)
    assert (await rename(async_client, admin_token, row)).status_code == 200


async def test_deleting_the_user_deletes_its_policies_and_audits_each(async_client, admin_token, maker):
    row = await add_user(maker)
    await add_policy(maker)
    other = await add_policy(maker, username=f"{OLD}-2")

    resp = await async_client.delete(f"/users/check/{row}", headers=auth(admin_token))

    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "deleted_policies": 1}
    assert await policies(maker) == {other: f"{OLD}-2"}
    entries = await audits(maker, "DELETE_USER")
    assert len(entries) == 1
    assert "192.0.2.1" in str(entries[0].old_value) and "grp-326" in str(entries[0].old_value)


async def test_deleting_one_attribute_of_the_user_keeps_its_policies(async_client, admin_token, maker):
    row = await add_user(maker)
    await add_user(maker, attribute="Expiration", value="01 Jan 2030")
    a = await add_policy(maker)
    resp = await async_client.delete(f"/users/check/{row}", headers=auth(admin_token))
    assert resp.json() == {"ok": True, "deleted_policies": 0}
    assert await policies(maker) == {a: OLD}


@pytest.mark.parametrize("to", ["", "  "])
async def test_a_user_cannot_be_renamed_to_an_empty_name(async_client, admin_token, maker, to):
    row = await add_user(maker)
    a = await add_policy(maker)
    assert (await rename(async_client, admin_token, row, to=to)).status_code == 422
    assert await policies(maker) == {a: OLD}


async def test_a_rename_that_only_changes_case_moves_them(async_client, admin_token, maker):
    row = await add_user(maker)
    a = await add_policy(maker)
    assert (await rename(async_client, admin_token, row, to="pol-326-Old")).status_code == 200
    assert await policies(maker) == {a: "pol-326-Old"}


async def test_names_that_only_look_alike_are_different_users(async_client, admin_token, maker):
    row = await add_user(maker, username="pol-326-stra\u00df")
    a = await add_policy(maker, username="pol-326-stra\u00df")
    await add_user(maker, username="pol-326-strass")
    assert (await rename(async_client, admin_token, row, to="pol-326-strass")).status_code == 409
    assert await policies(maker) == {a: "pol-326-stra\u00df"}


async def test_the_policies_go_with_the_password_not_with_auth_type(async_client, admin_token, maker):
    row = await add_user(maker)
    await add_user(maker, attribute="Auth-Type", value="Reject")
    a = await add_policy(maker)
    assert (await rename(async_client, admin_token, row)).status_code == 200
    assert await policies(maker) == {a: NEW}
