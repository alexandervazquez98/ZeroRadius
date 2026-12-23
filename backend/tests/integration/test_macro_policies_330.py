"""Access policies follow their RADIUS macro when it is edited, renamed or deleted (#330)."""

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.limiter import limiter
from app.models.models import AccessPolicyAssignment, AppAuditLog, RadGroupCheck, RadGroupReply, RadUserGroup

OLD, NEW = "mac-330-old", "mac-330-new"


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def maker(test_engine):
    limiter.reset()
    m = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def wipe():
        async with m() as db:
            for model in (RadGroupReply, RadGroupCheck, RadUserGroup):
                await db.execute(delete(model).where(model.groupname.like("mac-330%")))
            await db.execute(delete(AccessPolicyAssignment).where(AccessPolicyAssignment.username.like("usr-330%")))
            await db.execute(delete(AppAuditLog).where(
                AppAuditLog.target_user.like("usr-330%") | AppAuditLog.target_user.like("mac-330%")))
            await db.commit()

    await wipe()
    yield m
    await wipe()


async def add(maker, row) -> int | None:
    async with maker() as db:
        db.add(row)
        await db.commit()
        return getattr(row, "id", None)


async def add_attr(maker, name=OLD, model=RadGroupReply, attribute="Filter-Id", op=":=", value="v1") -> int:
    return await add(maker, model(groupname=name, attribute=attribute, op=op, value=value))


async def add_policy(maker, user="usr-330-a", group=OLD, nas_ip="192.0.2.1", active=1) -> int:
    return await add(maker, AccessPolicyAssignment(username=user, nas_ip=nas_ip, radius_group=group, is_active=active))


async def policies(maker) -> dict:
    async with maker() as db:
        rows = await db.execute(select(AccessPolicyAssignment).where(AccessPolicyAssignment.username.like("usr-330%")))
        return {r.id: r.radius_group for r in rows.scalars()}


async def attrs(maker, name) -> list:
    async with maker() as db:
        out = []
        for model in (RadGroupReply, RadGroupCheck):
            rows = await db.execute(select(model).where(model.groupname == name).order_by(model.id))
            out += [(r.attribute, r.op, r.value) for r in rows.scalars()]
        return out


async def audits(maker, action, target="%-330%") -> list:
    async with maker() as db:
        rows = await db.execute(select(AppAuditLog).where(
            AppAuditLog.action.like(f"%{action}"), AppAuditLog.target_user.like(target)))
        return rows.scalars().all()


async def usage(client, token, name=OLD):
    return await client.get("/groups/usage", params={"groupname": name}, headers=auth(token))


async def remove(client, token, name=OLD, **params):
    return await client.delete("/groups/policy", params={"groupname": name, **params}, headers=auth(token))


async def rename(client, token, new=NEW, old=OLD):
    return await client.put(
        "/groups/rename", params={"old_groupname": old, "new_groupname": new}, headers=auth(token))


# --- Usage -------------------------------------------------------------------


async def test_usage_lists_each_affected_user_once(async_client, admin_token, maker):
    await add_attr(maker)
    await add_policy(maker)
    await add_policy(maker, nas_ip="192.0.2.2", active=0)
    await add_policy(maker, user="usr-330-b")
    await add_policy(maker, user="usr-330-c", group="mac-330-other")
    await add(maker, RadUserGroup(username="usr-330-m", groupname=OLD, priority=1))

    body = (await usage(async_client, admin_token)).json()

    assert body["policies"] == 3
    assert body["users"] == [
        {"username": "usr-330-a", "policies": 2},
        {"username": "usr-330-b", "policies": 1},
        {"username": "usr-330-m", "policies": 0},
    ]
    assert body["token"]


async def test_usage_needs_an_administrator(async_client, helpdesk_token, maker):
    assert (await usage(async_client, helpdesk_token)).status_code == 403


# --- Delete ------------------------------------------------------------------


async def test_delete_in_use_is_refused_without_the_confirmation(async_client, superadmin_token, maker):
    await add_attr(maker)
    a = await add_policy(maker)

    resp = await remove(async_client, superadmin_token)

    assert resp.status_code == 409
    assert "1 user (1 access policy)" in resp.json()["detail"]
    assert await policies(maker) == {a: OLD}
    assert await attrs(maker, OLD) == [("Filter-Id", ":=", "v1")]
    assert await audits(maker, "DELETE") == []


async def test_confirmed_delete_takes_the_policies_and_audits_each(async_client, superadmin_token, maker):
    await add_attr(maker)
    await add_attr(maker, model=RadGroupCheck, attribute="NAS-IP-Address", op="==", value="192.0.2.1")
    await add_policy(maker)
    await add_policy(maker, user="usr-330-b", active=0)
    kept = await add_policy(maker, user="usr-330-c", group="mac-330-other")
    await add(maker, RadUserGroup(username="usr-330-m", groupname=OLD, priority=1))
    token = (await usage(async_client, superadmin_token)).json()["token"]

    resp = await remove(async_client, superadmin_token, confirm=token)

    assert resp.status_code == 200, resp.text
    assert resp.json()["deleted_policies"] == 2
    assert await policies(maker) == {kept: "mac-330-other"}
    assert await attrs(maker, OLD) == []
    async with maker() as db:
        assert (await db.execute(select(RadUserGroup).where(RadUserGroup.groupname == OLD))).first() is None
    entries = await audits(maker, "DELETE_MACRO")
    assert sorted(e.target_user for e in entries) == ["usr-330-a", "usr-330-b"]
    assert all(OLD in str(e.old_value) for e in entries)
    assert len(await audits(maker, "DELETE", target=OLD)) == 1


async def test_delete_asks_again_when_the_users_changed(async_client, superadmin_token, maker):
    await add_attr(maker)
    await add_policy(maker)
    token = (await usage(async_client, superadmin_token)).json()["token"]
    await add_policy(maker, user="usr-330-b")

    resp = await remove(async_client, superadmin_token, confirm=token)

    assert resp.status_code == 409
    assert "changed" in resp.json()["detail"]
    assert len(await policies(maker)) == 2
    assert await attrs(maker, OLD)


async def test_an_admin_cannot_delete_access_policies_through_their_macro(async_client, admin_token, maker):
    await add_attr(maker)
    a = await add_policy(maker)
    token = (await usage(async_client, admin_token)).json()["token"]

    resp = await remove(async_client, admin_token, confirm=token)

    assert resp.status_code == 403
    assert "superadmin" in resp.json()["detail"]
    assert await policies(maker) == {a: OLD}
    assert await attrs(maker, OLD)


async def test_an_admin_confirms_the_delete_of_a_macro_with_only_members(async_client, admin_token, maker):
    await add_attr(maker)
    await add(maker, RadUserGroup(username="usr-330-m", groupname=OLD, priority=1))
    assert (await remove(async_client, admin_token)).status_code == 409
    token = (await usage(async_client, admin_token)).json()["token"]
    assert (await remove(async_client, admin_token, confirm=token)).status_code == 200


async def test_delete_of_an_unused_macro_needs_no_confirmation(async_client, admin_token, maker):
    await add_attr(maker)
    resp = await remove(async_client, admin_token)
    assert resp.status_code == 200
    assert resp.json()["deleted_policies"] == 0
    assert await attrs(maker, OLD) == []


async def test_a_new_macro_with_a_deleted_name_gives_access_to_nobody(async_client, superadmin_token, maker):
    await add_attr(maker)
    await add_policy(maker)
    token = (await usage(async_client, superadmin_token)).json()["token"]
    assert (await remove(async_client, superadmin_token, confirm=token)).status_code == 200

    body = {"groupname": OLD, "attribute": "Filter-Id", "op": ":=", "value": "v2"}
    assert (await async_client.post("/groups/reply", json=body, headers=auth(superadmin_token))).status_code == 200
    assert (await usage(async_client, superadmin_token)).json()["users"] == []


@pytest.mark.parametrize("kind", ["reply", "check"])
async def test_a_new_macro_cannot_take_a_name_left_in_old_policies(async_client, admin_token, maker, kind):
    a = await add_policy(maker)  # left behind by an earlier version
    body = {"groupname": OLD, "attribute": "Filter-Id", "op": ":=", "value": "v"}

    resp = await async_client.post(f"/groups/{kind}", json=body, headers=auth(admin_token))

    assert resp.status_code == 409
    assert "1 access policy already uses" in resp.json()["detail"]
    assert await attrs(maker, OLD) == []
    assert await policies(maker) == {a: OLD}


async def test_an_existing_macro_in_use_still_takes_new_attributes(async_client, admin_token, maker):
    await add_attr(maker)
    await add_policy(maker)
    body = {"groupname": OLD, "attribute": "Session-Timeout", "op": ":=", "value": "60"}
    assert (await async_client.post("/groups/reply", json=body, headers=auth(admin_token))).status_code == 200


# --- Last attribute ----------------------------------------------------------


@pytest.mark.parametrize("model,kind", [(RadGroupReply, "reply"), (RadGroupCheck, "check")])
async def test_the_last_attribute_of_a_macro_in_use_cannot_be_deleted(async_client, admin_token, maker, model, kind):
    row = await add_attr(maker, model=model)
    await add_policy(maker)

    resp = await async_client.delete(f"/groups/{kind}/{row}", headers=auth(admin_token))
    assert resp.status_code == 409
    assert "last attribute" in resp.json()["detail"]
    assert await attrs(maker, OLD)

    await add_attr(maker, attribute="Session-Timeout", value="60")
    resp = await async_client.delete(f"/groups/{kind}/{row}", headers=auth(admin_token))
    assert resp.status_code == 200
    assert await attrs(maker, OLD) == [("Session-Timeout", ":=", "60")]


async def test_the_last_attribute_of_an_unused_macro_can_be_deleted(async_client, admin_token, maker):
    row = await add_attr(maker)
    assert (await async_client.delete(f"/groups/reply/{row}", headers=auth(admin_token))).status_code == 200


async def test_bandwidth_profile_in_use_cannot_disappear(async_client, superadmin_token, maker):
    from app.services.bandwidth_profiles import BANDWIDTH_ATTRIBUTE_MAP

    for attribute in BANDWIDTH_ATTRIBUTE_MAP.values():
        await add_attr(maker, attribute=attribute, value="1")
    await add_policy(maker)
    url = f"/access-policies/bandwidth-profiles/{OLD}"

    resp = await async_client.delete(url, headers=auth(superadmin_token))
    assert resp.status_code == 409
    assert len(await attrs(maker, OLD)) == len(BANDWIDTH_ATTRIBUTE_MAP)

    await add_attr(maker)
    assert (await async_client.delete(url, headers=auth(superadmin_token))).status_code == 200
    assert await attrs(maker, OLD) == [("Filter-Id", ":=", "v1")]


# --- Rename ------------------------------------------------------------------


async def test_rename_moves_the_policies_and_audits_each(async_client, admin_token, maker):
    await add_attr(maker)
    a, b = await add_policy(maker), await add_policy(maker, user="usr-330-b", active=0)

    resp = await rename(async_client, admin_token)

    assert resp.status_code == 200, resp.text
    assert resp.json()["moved_policies"] == 2
    assert await policies(maker) == {a: NEW, b: NEW}
    assert await attrs(maker, NEW) == [("Filter-Id", ":=", "v1")]
    entries = await audits(maker, "RENAME_MACRO")
    assert sorted(e.target_user for e in entries) == ["usr-330-a", "usr-330-b"]
    assert all(OLD in str(e.old_value) and NEW in str(e.new_value) for e in entries)


@pytest.mark.parametrize("taken_by", ["macro", "policy", "member"])
async def test_rename_to_a_taken_name_changes_nothing(async_client, admin_token, maker, taken_by):
    await add_attr(maker)
    a = await add_policy(maker)
    if taken_by == "macro":
        await add_attr(maker, name=NEW, model=RadGroupCheck, value="theirs")
    elif taken_by == "policy":
        await add_policy(maker, user="usr-330-b", group=NEW)
    else:
        await add(maker, RadUserGroup(username="usr-330-m", groupname=NEW, priority=1))

    resp = await rename(async_client, admin_token)

    assert resp.status_code == 409
    assert NEW in resp.json()["detail"]
    assert (await policies(maker))[a] == OLD
    assert await attrs(maker, OLD) == [("Filter-Id", ":=", "v1")]


async def test_rename_to_the_same_name_or_only_the_case(async_client, admin_token, maker):
    await add_attr(maker)
    a = await add_policy(maker)
    assert (await rename(async_client, admin_token, new=OLD)).status_code == 200
    assert await policies(maker) == {a: OLD}
    upper = "mac-330-OLD"
    assert (await rename(async_client, admin_token, new=upper)).status_code == 200
    assert await policies(maker) == {a: upper}


@pytest.mark.parametrize("bad", ["   ", "x" * 65])
async def test_rename_to_an_invalid_name(async_client, admin_token, maker, bad):
    await add_attr(maker)
    assert (await rename(async_client, admin_token, new=bad)).status_code in (400, 422)
    assert await attrs(maker, OLD)


# --- Edit an attribute -------------------------------------------------------


@pytest.mark.parametrize("model,kind", [(RadGroupReply, "reply"), (RadGroupCheck, "check")])
async def test_regression_editing_the_operator_is_saved(async_client, admin_token, maker, model, kind):
    row = await add_attr(maker, model=model, op=":=")
    body = {"groupname": OLD, "attribute": "Filter-Id", "op": "+=", "value": "v2"}

    resp = await async_client.put(f"/groups/{kind}/{row}", json=body, headers=auth(admin_token))

    assert resp.status_code == 200
    assert resp.json()["op"] == "+="
    assert await attrs(maker, OLD) == [("Filter-Id", "+=", "v2")]
    [entry] = await audits(maker, "UPDATE", target=OLD)
    assert ":=" in str(entry.old_value) and "+=" in str(entry.new_value)


async def test_editing_cannot_move_an_attribute_to_another_macro(async_client, admin_token, maker):
    row = await add_attr(maker)
    body = {"groupname": NEW, "attribute": "Filter-Id", "op": ":=", "value": "v1"}
    resp = await async_client.put(f"/groups/reply/{row}", json=body, headers=auth(admin_token))
    assert resp.status_code == 422
    assert await attrs(maker, OLD) == [("Filter-Id", ":=", "v1")]
