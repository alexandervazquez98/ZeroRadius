"""RADIUS users marked as AI assistants are shown apart from people (#395)."""

from __future__ import annotations

import pytest
from sqlalchemy import delete, or_, select

from app.models.models import (
    AccessPolicyAssignment, AppAuditLog, RadCheck, RadGroupCheck, RadGroupReply, RadPostAuth, RadUserGroup,
)
from app.services.device_access import AI_ASSISTANT_GROUP, SERVICE_ACCOUNT_GROUP
from tests.integration.test_change_author_359 import (  # noqa: F401 (fixtures)
    AUTOMATIC, both_places, ios, listed as commits, repo, stored,
)
from tests.integration.test_change_control_272 import add_nas, auth, maker, on  # noqa: F401 (fixtures)

NAS = "203.0.113.95"
LAST_PRIORITY = 2147483647
LOGINS = [
    ("t395-person", "Access-Accept"),
    ("t395-ai", "Access-Accept"),
    ("t395-ai", "Access-Reject"),
    ("t395-svc", "Access-Accept"),
    ("t395-both", "Access-Accept"),
    ("t395-unknown", "Access-Reject"),
    ("", "Access-Reject"),
]


@pytest.fixture
async def data(maker):
    async def wipe():
        async with maker() as db:
            await db.execute(delete(RadPostAuth).where(RadPostAuth.nas_ip_address == NAS))
            for model in (RadCheck, RadUserGroup, AccessPolicyAssignment):
                await db.execute(delete(model).where(model.username.like("t395-%")))
            for model in (RadGroupReply, RadGroupCheck, RadUserGroup):
                await db.execute(delete(model).where(
                    or_(model.groupname.like("t395-%"), model.groupname == AI_ASSISTANT_GROUP)
                ))
            await db.commit()

    await wipe()
    async with maker() as db:
        for name in ("t395-person", "t395-ai", "t395-svc", "t395-both"):
            db.add(RadCheck(username=name, attribute="Cleartext-Password", op=":=", value="x"))
        db.add_all(RadPostAuth(username=u, reply=r, nas_ip_address=NAS) for u, r in LOGINS)
        db.add_all([
            RadUserGroup(username="t395-ai", groupname=AI_ASSISTANT_GROUP, priority=LAST_PRIORITY),
            RadUserGroup(username="t395-svc", groupname=SERVICE_ACCOUNT_GROUP, priority=1000),
            # Only reachable by editing the database: the API refuses it.
            RadUserGroup(username="t395-both", groupname=SERVICE_ACCOUNT_GROUP, priority=1000),
            RadUserGroup(username="t395-both", groupname=AI_ASSISTANT_GROUP, priority=LAST_PRIORITY),
        ])
        await db.commit()
    yield maker
    await wipe()


async def logins(client, token, **params):
    resp = await client.get("/audit/access", headers=auth(token), params={"nas_ip": NAS, **params})
    assert resp.status_code == 200, resp.text
    return sorted((r["username"], r["reply"]) for r in resp.json())


async def groups_of(maker, username):
    async with maker() as db:
        rows = await db.execute(
            select(RadUserGroup.groupname, RadUserGroup.priority).where(RadUserGroup.username == username)
        )
        return sorted(tuple(r) for r in rows.all())


async def assign(client, token, username, groupname, priority=1):
    return await client.post(
        "/groups/assign", headers=auth(token),
        json={"username": username, "groupname": groupname, "priority": priority},
    )


async def row_id(maker, username):
    async with maker() as db:
        return await db.scalar(select(RadCheck.id).where(RadCheck.username == username))


# --- System Audit ---

async def test_each_login_is_in_exactly_one_tab_and_service_wins(async_client, admin_token, data):
    tabs = {a: await logins(async_client, admin_token, accounts=a) for a in ("people", "service", "ai")}
    assert tabs["ai"] == [("t395-ai", "Access-Accept"), ("t395-ai", "Access-Reject")]
    assert tabs["service"] == [("t395-both", "Access-Accept"), ("t395-svc", "Access-Accept")]
    assert tabs["people"] == [
        ("", "Access-Reject"), ("t395-person", "Access-Accept"), ("t395-unknown", "Access-Reject")
    ]
    assert sorted(sum(tabs.values(), [])) == sorted(LOGINS)


async def test_without_the_parameter_every_login_is_listed(async_client, admin_token, data):
    assert await logins(async_client, admin_token) == sorted(LOGINS)


async def test_search_nas_filter_and_pages_work_in_the_ai_tab(async_client, admin_token, data):
    assert await logins(async_client, admin_token, accounts="ai", search="reject") == [
        ("t395-ai", "Access-Reject")
    ]
    assert await logins(async_client, admin_token, accounts="ai", nas_ip="198.51.100.1") == []
    pages = [await logins(async_client, admin_token, accounts="ai", skip=n, limit=1) for n in range(3)]
    assert [len(p) for p in pages] == [1, 1, 0]


# --- Mark ---

async def test_marking_is_audited_and_goes_last_in_radius(async_client, admin_token, data):
    resp = await assign(async_client, admin_token, "t395-person", "ZR-AI-Assistants ", priority=0)
    assert resp.status_code == 200, resp.text
    assert await groups_of(data, "t395-person") == [(AI_ASSISTANT_GROUP, LAST_PRIORITY)]
    async with data() as db:
        entry = (await db.execute(
            select(AppAuditLog).where(AppAuditLog.target_user == "t395-person").order_by(AppAuditLog.id.desc())
        )).scalars().first()
    assert entry is not None and entry.table_affected == "radusergroup"
    assert AI_ASSISTANT_GROUP in entry.new_value

    resp = await async_client.delete(
        f"/groups/user/t395-person/{AI_ASSISTANT_GROUP}", headers=auth(admin_token)
    )
    assert resp.status_code == 200
    assert await groups_of(data, "t395-person") == []


@pytest.mark.parametrize("name, held, wanted", [
    ("t395-svc", SERVICE_ACCOUNT_GROUP, AI_ASSISTANT_GROUP),
    ("T395-SVC", SERVICE_ACCOUNT_GROUP, AI_ASSISTANT_GROUP.upper()),
    ("t395-ai", AI_ASSISTANT_GROUP, SERVICE_ACCOUNT_GROUP),
    ("T395-Ai", AI_ASSISTANT_GROUP, SERVICE_ACCOUNT_GROUP + " "),
])
async def test_an_account_cannot_have_both_marks(async_client, admin_token, data, name, held, wanted):
    resp = await assign(async_client, admin_token, name, wanted)
    assert resp.status_code == 409, resp.text
    async with data() as db:
        rows = (await db.execute(
            select(RadUserGroup.groupname).where(RadUserGroup.username.in_([name, name.lower()]))
        )).scalars().all()
    assert rows == [held]


async def test_marking_needs_the_same_role_as_service_accounts(async_client, helpdesk_token, data):
    resp = await assign(async_client, helpdesk_token, "t395-person", AI_ASSISTANT_GROUP)
    assert resp.status_code == 403


async def test_the_users_list_flags_ai_assistants(async_client, admin_token, data):
    resp = await async_client.get("/users", headers=auth(admin_token))
    flags = {u["username"]: u["ai_assistant"] for u in resp.json() if u["username"].startswith("t395-")}
    assert flags == {"t395-person": False, "t395-ai": True, "t395-svc": False, "t395-both": False}


# --- The group gives no permission ---

@pytest.mark.parametrize("kind", ["reply", "check"])
async def test_the_group_takes_no_attributes(async_client, superadmin_token, data, kind):
    resp = await async_client.post(
        f"/groups/{kind}", headers=auth(superadmin_token),
        json={"groupname": "ZR-AI-Assistants", "attribute": "Service-Type", "op": ":=", "value": "Login-User"},
    )
    assert resp.status_code == 422, resp.text


async def macro(maker, name, member=None):
    async with maker() as db:
        db.add(RadGroupReply(groupname=name, attribute="Service-Type", op=":=", value="Login-User"))
        if member:
            db.add(RadUserGroup(username=member, groupname=name, priority=1))
        await db.commit()


async def rename(client, token, old, new):
    return await client.put(
        "/groups/rename", headers=auth(token), params={"old_groupname": old, "new_groupname": new}
    )


async def test_a_macro_cannot_be_renamed_into_the_group(async_client, superadmin_token, data):
    async with data() as db:  # nobody is marked yet, so the name is free
        await db.execute(delete(RadUserGroup).where(RadUserGroup.groupname == AI_ASSISTANT_GROUP))
        await db.commit()
    await macro(data, "t395-macro")
    resp = await rename(async_client, superadmin_token, "t395-macro", AI_ASSISTANT_GROUP)
    assert resp.status_code == 422, resp.text


async def test_a_rename_cannot_give_an_ai_assistant_the_service_mark(async_client, superadmin_token, data):
    async with data() as db:
        await db.execute(delete(RadUserGroup).where(RadUserGroup.groupname == SERVICE_ACCOUNT_GROUP))
        await db.commit()
    await macro(data, "t395-macro", member="t395-ai")
    resp = await rename(async_client, superadmin_token, "t395-macro", SERVICE_ACCOUNT_GROUP)
    assert resp.status_code == 409, resp.text
    assert (await rename(async_client, superadmin_token, "t395-macro", "t395-other")).status_code == 200


async def test_the_group_cannot_be_used_by_an_access_policy_or_bandwidth_profile(
    async_client, superadmin_token, data
):
    for path, body in [
        ("/access-policies/assignments",
         {"username": "t395-person", "nas_ip": "192.0.2.77", "radius_group": AI_ASSISTANT_GROUP}),
        ("/access-policies/assignments/bulk",
         {"username": "t395-person", "nas_ips": ["192.0.2.77"], "radius_group": AI_ASSISTANT_GROUP}),
        ("/access-policies/bandwidth-profiles",
         {"name": AI_ASSISTANT_GROUP, "downlink_high": "2", "uplink_high": "2",
          "downlink_low": "1", "uplink_low": "1"}),
    ]:
        resp = await async_client.post(path, headers=auth(superadmin_token), json=body)
        assert resp.status_code == 422, (path, resp.status_code, resp.text)
        assert "reserved" in resp.text, (path, resp.text)


# --- Rename and delete the user ---

async def update_user(client, token, maker, old, **body):
    return await client.put(
        f"/users/check/{await row_id(maker, old)}", headers=auth(token), json=body
    )


async def test_renaming_the_user_keeps_the_mark(async_client, admin_token, data):
    resp = await update_user(async_client, admin_token, data, "t395-ai", username="t395-renamed")
    assert resp.status_code == 200, resp.text
    assert await groups_of(data, "t395-ai") == []
    assert await groups_of(data, "t395-renamed") == [(AI_ASSISTANT_GROUP, LAST_PRIORITY)]


async def test_renaming_onto_a_service_account_is_refused(async_client, admin_token, data):
    resp = await update_user(async_client, admin_token, data, "t395-ai", username="t395-svc")
    assert resp.status_code == 409, resp.text
    assert await groups_of(data, "t395-ai") == [(AI_ASSISTANT_GROUP, LAST_PRIORITY)]
    assert await groups_of(data, "t395-svc") == [(SERVICE_ACCOUNT_GROUP, 1000)]


async def test_a_refused_rename_leaves_the_mark_where_it_was(async_client, admin_token, data):
    async with data() as db:
        db.add(AccessPolicyAssignment(username="t395-ai", nas_ip="192.0.2.78", radius_group="t395-macro"))
        db.add(AccessPolicyAssignment(username="t395-person", nas_ip="192.0.2.78", radius_group="t395-macro"))
        await db.commit()
    resp = await update_user(async_client, admin_token, data, "t395-ai", username="t395-person")
    assert resp.status_code == 409, resp.text
    assert await groups_of(data, "t395-ai") == [(AI_ASSISTANT_GROUP, LAST_PRIORITY)]
    assert await groups_of(data, "t395-person") == []


async def test_renaming_a_service_account_still_drops_its_mark(async_client, admin_token, data):
    resp = await update_user(async_client, admin_token, data, "t395-svc", username="t395-renamed")
    assert resp.status_code == 200, resp.text
    assert await groups_of(data, "t395-svc") == []
    assert await groups_of(data, "t395-renamed") == []


async def test_deleting_the_user_removes_the_mark(async_client, admin_token, data):
    resp = await async_client.delete(
        f"/users/check/{await row_id(data, 't395-ai')}", headers=auth(admin_token)
    )
    assert resp.status_code == 200, resp.text
    assert await groups_of(data, "t395-ai") == []
    async with data() as db:
        entry = (await db.execute(
            select(AppAuditLog).where(AppAuditLog.target_user == "t395-ai",
                                      AppAuditLog.table_affected == "radusergroup")
            .order_by(AppAuditLog.id.desc())
        )).scalars().first()
    assert AI_ASSISTANT_GROUP in entry.old_value


# --- Configuration history and Change Control ---

async def test_changes_of_an_ai_assistant_are_shown_and_filtered_as_such(
    async_client, auditor_token, data, on, repo
):
    nas_id = await add_nas(data)
    await ios(data, "T395-AI")
    await stored(async_client, repo, nas_id)
    ai = {"type": "ai", "name": "t395-ai"}
    assert await both_places(async_client, auditor_token, nas_id) == ([ai], [ai])
    assert (await commits(async_client, auditor_token, "?author=ai"))["total"] == 1
    for other in ("automatic", "user"):
        assert (await commits(async_client, auditor_token, f"?author={other}"))["total"] == 0

    async with data() as db:  # unmarking later does not move past changes
        await db.execute(delete(RadUserGroup).where(RadUserGroup.username == "t395-ai"))
        await db.commit()
    assert await both_places(async_client, auditor_token, nas_id) == ([ai], [ai])


async def test_an_account_with_both_marks_is_automatic(async_client, auditor_token, data, on, repo):
    nas_id = await add_nas(data)
    await ios(data, "t395-both")
    await stored(async_client, repo, nas_id)
    assert await both_places(async_client, auditor_token, nas_id) == ([AUTOMATIC], [AUTOMATIC])
    assert (await commits(async_client, auditor_token, "?author=ai"))["total"] == 0
