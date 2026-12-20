"""Replica update orders (#251): POST /nodes/{node}/update-orders and cancel,
plus the `update` and `primary_health` fields of GET /nodes."""

import itertools
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, select, update

from app.models.models import (
    AdminUser,
    AppAuditLog,
    Deployment,
    NodeHeartbeat,
    PrimaryHealth,
    UpdateOrder,
)

PASSWORD = "TestPassword1!"
# Hash of PASSWORD, as seeded in conftest.py; other tests may change it.
PASSWORD_HASH = "$2b$12$o1OT5/N.USFa0TLuT482HOhFm1UtQ/BQhnZ.si36AZgZbFp0Sjzgu"
SHA = "a" * 40


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


_client_ips = itertools.count(1)


def auth(token):
    # A distinct client address per call keeps the rate limiter out of the way.
    n = next(_client_ips)
    return {
        "Authorization": f"Bearer {token}",
        "X-Forwarded-For": f"10.251.{n // 250}.{n % 250 + 1}",
    }


def hb(name, role, version, age=5):
    sent = now() - timedelta(seconds=age)
    return NodeHeartbeat(
        node_name=name,
        node_role=role,
        sent_at=sent,
        received_at=sent,
        first_seen_at=sent - timedelta(days=1),
        replication_lag_seconds=None,
        queue_backlog=0,
        status_server="ok",
        app_version=version,
    )


def order(node, state="pending", version="1.13.0", minutes_ago=1, expires_in=29, **kw):
    t = now() - timedelta(minutes=minutes_ago)
    return UpdateOrder(
        node_name=node,
        version=version,
        tag=f"v{version}",
        commit_sha=SHA,
        authorized_by="test_superadmin",
        authorized_at=t,
        expires_at=now() + timedelta(minutes=expires_in),
        state=state,
        updated_at=t,
        **kw,
    )


@pytest.fixture(autouse=True)
async def clean(test_db, monkeypatch):
    monkeypatch.delenv("UPDATE_SOAK_MINUTES", raising=False)
    monkeypatch.delenv("UPDATE_ORDER_TTL_MINUTES", raising=False)
    for model in (UpdateOrder, Deployment, PrimaryHealth, NodeHeartbeat):
        await test_db.execute(delete(model))
    await test_db.execute(
        update(AdminUser)
        .where(AdminUser.username == "test_superadmin")
        .values(hashed_password=PASSWORD_HASH)
    )
    await test_db.execute(
        delete(AppAuditLog).where(AppAuditLog.table_affected == "update_orders")
    )
    await test_db.commit()


@pytest.fixture
async def ready(test_db):
    """Primary on 1.13.0 healthy for 2 h with a deployment row; replicas b and c on 1.12.0."""
    test_db.add_all(
        [
            hb("radius-a", "primary", "1.13.0"),
            hb("radius-b", "replica", "1.12.0"),
            hb("radius-c", "replica", "1.12.0"),
            Deployment(
                node_name="radius-a",
                version="1.13.0",
                tag="v1.13.0",
                commit_sha=SHA,
                deployed_at=now() - timedelta(hours=3),
                result="deployed",
            ),
            PrimaryHealth(
                id=1,
                version="1.13.0",
                healthy_since=now() - timedelta(hours=2),
                updated_at=now(),
            ),
        ]
    )
    await test_db.commit()


async def authorize(client, token, node="radius-b", password=PASSWORD):
    return await client.post(
        f"/nodes/{node}/update-orders", json={"password": password}, headers=auth(token)
    )


async def orders(db):
    await db.rollback()
    return (await db.execute(select(UpdateOrder).order_by(UpdateOrder.id))).scalars().all()


async def audit(db, action):
    await db.rollback()
    return (
        (await db.execute(select(AppAuditLog).where(AppAuditLog.action == action)))
        .scalars()
        .all()
    )


# ------------------------------------------------------------- authorize ---


async def test_superadmin_authorizes_an_order(async_client, superadmin_token, test_db, ready):
    resp = await authorize(async_client, superadmin_token)

    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["node_name"] == "radius-b"
    assert body["version"] == "1.13.0"
    assert body["tag"] == "v1.13.0"
    assert body["commit_sha"] == SHA
    assert body["authorized_by"] == "test_superadmin"
    assert body["state"] == "pending"
    authorized = datetime.strptime(body["authorized_at"], "%Y-%m-%dT%H:%M:%SZ")
    expires = datetime.strptime(body["expires_at"], "%Y-%m-%dT%H:%M:%SZ")
    assert expires - authorized == timedelta(minutes=30)
    (stored,) = await orders(test_db)
    assert stored.id == body["id"] and stored.state == "pending"


async def test_order_ttl_is_configurable(async_client, superadmin_token, ready, monkeypatch):
    monkeypatch.setenv("UPDATE_ORDER_TTL_MINUTES", "10")
    body = (await authorize(async_client, superadmin_token)).json()
    authorized = datetime.strptime(body["authorized_at"], "%Y-%m-%dT%H:%M:%SZ")
    expires = datetime.strptime(body["expires_at"], "%Y-%m-%dT%H:%M:%SZ")
    assert expires - authorized == timedelta(minutes=10)


@pytest.mark.parametrize("token_fixture", ["admin_token", "helpdesk_token", "auditor_token", "readonly_token"])
async def test_only_superadmin_may_authorize(async_client, test_db, ready, request, token_fixture):
    resp = await authorize(async_client, request.getfixturevalue(token_fixture))

    assert resp.status_code == 403
    assert await orders(test_db) == []


async def test_authorize_requires_a_token(async_client, ready):
    resp = await async_client.post("/nodes/radius-b/update-orders", json={"password": PASSWORD})
    assert resp.status_code in (401, 403)


async def test_wrong_password_creates_no_order(async_client, superadmin_token, test_db, ready):
    resp = await authorize(async_client, superadmin_token, password="not-the-password")

    assert resp.status_code == 403
    assert "password" in resp.json()["detail"].lower()
    assert await orders(test_db) == []
    assert await audit(test_db, "update_order_authorize") == []


async def test_authorize_is_audited(async_client, superadmin_token, test_db, ready):
    resp = await authorize(async_client, superadmin_token)

    (entry,) = await audit(test_db, "update_order_authorize")
    assert entry.admin_user == "test_superadmin"
    assert entry.table_affected == "update_orders"
    assert json.loads(entry.new_value) == {
        "order_id": resp.json()["id"],
        "node": "radius-b",
        "version": "1.13.0",
        "tag": "v1.13.0",
        "sha": SHA,
    }


async def test_unknown_node_is_404(async_client, superadmin_token, ready):
    resp = await authorize(async_client, superadmin_token, node="radius-zz")
    assert resp.status_code == 404


# S6 refusals ---------------------------------------------------------------


async def test_refuses_the_primary(async_client, superadmin_token, test_db, ready):
    resp = await authorize(async_client, superadmin_token, node="radius-a")
    assert resp.status_code == 409
    assert "not a replica" in resp.json()["detail"]
    assert await orders(test_db) == []


async def test_refuses_a_replica_without_a_fresh_heartbeat(async_client, superadmin_token, test_db, ready):
    await test_db.execute(delete(NodeHeartbeat).where(NodeHeartbeat.node_name == "radius-b"))
    test_db.add(hb("radius-b", "replica", "1.12.0", age=600))
    await test_db.commit()

    resp = await authorize(async_client, superadmin_token)

    assert resp.status_code == 409
    assert "heartbeat" in resp.json()["detail"]
    assert await orders(test_db) == []


async def test_refuses_a_replica_already_on_the_primary_version(async_client, superadmin_token, test_db, ready):
    await test_db.execute(delete(NodeHeartbeat).where(NodeHeartbeat.node_name == "radius-b"))
    test_db.add(hb("radius-b", "replica", "1.13.0"))
    await test_db.commit()

    resp = await authorize(async_client, superadmin_token)

    assert resp.status_code == 409
    assert "already runs" in resp.json()["detail"]


async def test_refuses_before_the_soak_is_reached(async_client, superadmin_token, test_db, ready):
    await test_db.execute(delete(PrimaryHealth))
    test_db.add(
        PrimaryHealth(id=1, version="1.13.0", healthy_since=now() - timedelta(minutes=59), updated_at=now())
    )
    await test_db.commit()

    resp = await authorize(async_client, superadmin_token)

    assert resp.status_code == 409
    assert "soak" in resp.json()["detail"].lower()
    assert await orders(test_db) == []


async def test_accepts_once_the_soak_is_reached(async_client, superadmin_token, test_db, ready):
    await test_db.execute(delete(PrimaryHealth))
    test_db.add(
        PrimaryHealth(id=1, version="1.13.0", healthy_since=now() - timedelta(minutes=61), updated_at=now())
    )
    await test_db.commit()

    assert (await authorize(async_client, superadmin_token)).status_code == 201


async def test_soak_is_configurable(async_client, superadmin_token, test_db, ready, monkeypatch):
    monkeypatch.setenv("UPDATE_SOAK_MINUTES", "180")  # healthy for 2 h only
    resp = await authorize(async_client, superadmin_token)
    assert resp.status_code == 409
    assert "180" in resp.json()["detail"]


async def test_refuses_when_the_primary_is_not_healthy(async_client, superadmin_token, test_db, ready):
    await test_db.execute(delete(PrimaryHealth))
    test_db.add(PrimaryHealth(id=1, version="1.13.0", healthy_since=None, updated_at=now()))
    await test_db.commit()

    resp = await authorize(async_client, superadmin_token)

    assert resp.status_code == 409
    assert "not healthy" in resp.json()["detail"]


async def test_refuses_when_the_primary_is_red_now(async_client, superadmin_token, test_db, ready):
    # The beacon row still says healthy, but the primary stopped reporting.
    await test_db.execute(delete(NodeHeartbeat).where(NodeHeartbeat.node_name == "radius-a"))
    test_db.add(hb("radius-a", "primary", "1.13.0", age=600))
    await test_db.commit()

    resp = await authorize(async_client, superadmin_token)

    assert resp.status_code == 409


async def test_refuses_without_a_deployment_record(async_client, superadmin_token, test_db, ready):
    await test_db.execute(delete(Deployment))
    await test_db.commit()

    resp = await authorize(async_client, superadmin_token)

    assert resp.status_code == 409
    assert "scripts/deploy/deploy.sh" in resp.json()["detail"]
    assert await orders(test_db) == []


async def test_uses_the_latest_deployment_of_the_version(async_client, superadmin_token, test_db, ready):
    test_db.add(
        Deployment(
            node_name="radius-a",
            version="1.13.0",
            tag="v1.13.0",
            commit_sha="b" * 40,
            deployed_at=now() - timedelta(minutes=5),
            result="deployed",
        )
    )
    await test_db.commit()

    resp = await authorize(async_client, superadmin_token)

    assert resp.json()["commit_sha"] == "b" * 40


# #253 replica-incompatible releases ------------------------------------------

REASON = "drops nodes.legacy_flag, which v1.12.0 still reads"


async def flag_deployment(db, reason=REASON):
    await db.execute(update(Deployment).values(replica_incompatible=reason))
    await db.commit()


async def test_refuses_a_replica_incompatible_release(async_client, superadmin_token, test_db, ready):
    await flag_deployment(test_db)

    resp = await authorize(async_client, superadmin_token)

    assert resp.status_code == 409
    # Only the first letter is raised: the operator's reason keeps its case.
    assert resp.json()["detail"] == (
        f"V1.13.0 cannot be applied to replicas by an update order: {REASON}. "
        "Update each replica by hand: docs/ha-guide.md (manual replica update)."
    )
    assert await orders(test_db) == []


async def test_nodes_show_a_replica_incompatible_release_as_blocked(async_client, admin_token, test_db, ready):
    await flag_deployment(test_db)

    _, nodes = await get_nodes(async_client, admin_token)

    upd = nodes["radius-b"]["update"]
    assert upd["state"] == "update available"
    assert upd["offer"] is None
    assert REASON in upd["blocked_reason"]
    assert "manual replica update" in upd["blocked_reason"]


async def test_an_unflagged_release_is_still_authorized(async_client, superadmin_token, test_db, ready):
    resp = await authorize(async_client, superadmin_token)
    assert resp.status_code in (200, 201)


async def test_only_the_latest_deployment_of_the_version_decides(async_client, superadmin_token, test_db, ready):
    await flag_deployment(test_db)
    test_db.add(
        Deployment(
            node_name="radius-a", version="1.13.0", tag="v1.13.0", commit_sha="b" * 40,
            deployed_at=now() - timedelta(minutes=5), result="deployed",
        )
    )
    await test_db.commit()

    resp = await authorize(async_client, superadmin_token)

    assert resp.status_code in (200, 201)


# S5 one at a time ----------------------------------------------------------


async def test_a_pending_order_blocks_every_other_node(async_client, superadmin_token, test_db, ready):
    test_db.add(order("radius-b"))
    await test_db.commit()

    resp = await authorize(async_client, superadmin_token, node="radius-c")

    assert resp.status_code == 409
    assert "radius-b" in resp.json()["detail"]
    assert len(await orders(test_db)) == 1


async def test_a_pending_order_blocks_the_same_node_too(async_client, superadmin_token, test_db, ready):
    test_db.add(order("radius-b"))
    await test_db.commit()

    assert (await authorize(async_client, superadmin_token)).status_code == 409


async def test_a_running_order_blocks(async_client, superadmin_token, test_db, ready):
    test_db.add(order("radius-b", state="running", expires_in=-10))
    await test_db.commit()

    assert (await authorize(async_client, superadmin_token, node="radius-c")).status_code == 409


async def test_an_expired_order_does_not_block(async_client, superadmin_token, test_db, ready):
    test_db.add(order("radius-b", expires_in=-1))
    await test_db.commit()

    assert (await authorize(async_client, superadmin_token, node="radius-c")).status_code == 201


async def test_a_cancelled_order_does_not_block(async_client, superadmin_token, test_db, ready):
    test_db.add(order("radius-b", state="cancelled"))
    await test_db.commit()

    assert (await authorize(async_client, superadmin_token, node="radius-c")).status_code == 201


@pytest.mark.parametrize("state", ["failed", "rolled_back"])
async def test_a_failed_update_blocks_other_nodes_but_not_the_same_one(
    async_client, superadmin_token, test_db, ready, state
):
    test_db.add(order("radius-b", state=state))
    await test_db.commit()

    blocked = await authorize(async_client, superadmin_token, node="radius-c")
    again = await authorize(async_client, superadmin_token, node="radius-b")

    assert blocked.status_code == 409
    assert "radius-b" in blocked.json()["detail"]
    assert again.status_code == 201


async def test_a_succeeded_update_does_not_block(async_client, superadmin_token, test_db, ready):
    test_db.add(order("radius-b", state="succeeded"))
    await test_db.commit()

    assert (await authorize(async_client, superadmin_token, node="radius-c")).status_code == 201


# ---------------------------------------------------------------- cancel ---


async def cancel(client, token, order_id, password=PASSWORD):
    return await client.post(
        f"/nodes/update-orders/{order_id}/cancel", json={"password": password}, headers=auth(token)
    )


async def test_superadmin_cancels_a_pending_order(async_client, superadmin_token, test_db, ready):
    test_db.add(order("radius-b"))
    await test_db.commit()
    (pending,) = await orders(test_db)
    order_id = pending.id

    resp = await cancel(async_client, superadmin_token, order_id)

    assert resp.status_code == 200, resp.text
    assert resp.json()["state"] == "cancelled"
    assert (await orders(test_db))[0].state == "cancelled"
    (entry,) = await audit(test_db, "update_order_cancel")
    assert entry.admin_user == "test_superadmin" and entry.table_affected == "update_orders"
    assert json.loads(entry.new_value) == {
        "order_id": order_id,
        "node": "radius-b",
        "version": "1.13.0",
        "tag": "v1.13.0",
        "sha": SHA,
    }


async def test_cancel_needs_the_password(async_client, superadmin_token, test_db, ready):
    test_db.add(order("radius-b"))
    await test_db.commit()
    (pending,) = await orders(test_db)

    resp = await cancel(async_client, superadmin_token, pending.id, password="nope")

    assert resp.status_code == 403
    assert (await orders(test_db))[0].state == "pending"
    assert await audit(test_db, "update_order_cancel") == []


async def test_only_superadmin_may_cancel(async_client, admin_token, test_db, ready):
    test_db.add(order("radius-b"))
    await test_db.commit()
    (pending,) = await orders(test_db)

    assert (await cancel(async_client, admin_token, pending.id)).status_code == 403
    assert (await orders(test_db))[0].state == "pending"


@pytest.mark.parametrize("state", ["cancelled", "running", "succeeded", "failed", "rolled_back"])
async def test_only_a_pending_order_can_be_cancelled(async_client, superadmin_token, test_db, ready, state):
    test_db.add(order("radius-b", state=state))
    await test_db.commit()
    (row,) = await orders(test_db)

    resp = await cancel(async_client, superadmin_token, row.id)

    assert resp.status_code == 409
    assert (await orders(test_db))[0].state == state


async def test_an_expired_order_cannot_be_cancelled(async_client, superadmin_token, test_db, ready):
    test_db.add(order("radius-b", expires_in=-1))
    await test_db.commit()
    (row,) = await orders(test_db)

    resp = await cancel(async_client, superadmin_token, row.id)

    assert resp.status_code == 409
    assert "expired" in resp.json()["detail"]


async def test_cancel_unknown_order_is_404(async_client, superadmin_token, ready):
    assert (await cancel(async_client, superadmin_token, 9999)).status_code == 404


# ------------------------------------------------------------- GET /nodes ---


async def get_nodes(client, token):
    resp = await client.get("/nodes", headers=auth(token))
    assert resp.status_code == 200
    body = resp.json()
    return body, {n["node_name"]: n for n in body["nodes"]}


async def test_nodes_report_primary_health(async_client, admin_token, ready):
    body, _ = await get_nodes(async_client, admin_token)

    ph = body["primary_health"]
    assert ph["version"] == "1.13.0"
    assert ph["soak_seconds"] == 3600
    assert ph["healthy_seconds"] == pytest.approx(7200, abs=5)
    assert ph["healthy_since"].endswith("Z")


async def test_nodes_report_an_offer_for_each_eligible_replica(async_client, admin_token, ready):
    _, nodes = await get_nodes(async_client, admin_token)

    assert nodes["radius-a"]["update"] is None
    upd = nodes["radius-b"]["update"]
    assert upd["state"] == "update available"
    assert upd["target_version"] == "1.13.0"
    assert upd["offer"] == {"version": "1.13.0", "tag": "v1.13.0", "commit_sha": SHA}
    assert upd["blocked_reason"] is None
    assert upd["order_id"] is None


async def test_nodes_without_soak_show_the_reason_and_no_offer(async_client, admin_token, test_db, ready):
    await test_db.execute(delete(PrimaryHealth))
    test_db.add(
        PrimaryHealth(id=1, version="1.13.0", healthy_since=now() - timedelta(minutes=5), updated_at=now())
    )
    await test_db.commit()

    body, nodes = await get_nodes(async_client, admin_token)

    upd = nodes["radius-b"]["update"]
    assert upd["state"] == "update available"
    assert upd["offer"] is None
    assert "soak" in upd["blocked_reason"]
    assert body["primary_health"]["healthy_seconds"] == pytest.approx(300, abs=5)


async def test_nodes_up_to_date_replica(async_client, admin_token, test_db, ready):
    await test_db.execute(delete(NodeHeartbeat).where(NodeHeartbeat.node_name == "radius-b"))
    test_db.add(hb("radius-b", "replica", "1.13.0"))
    await test_db.commit()

    _, nodes = await get_nodes(async_client, admin_token)

    assert nodes["radius-b"]["update"]["state"] == "up to date"
    assert nodes["radius-b"]["update"]["offer"] is None


async def test_nodes_show_the_pending_order_as_updating(async_client, admin_token, test_db, ready):
    test_db.add(order("radius-b"))
    await test_db.commit()
    (row,) = await orders(test_db)

    _, nodes = await get_nodes(async_client, admin_token)

    upd = nodes["radius-b"]["update"]
    assert upd["state"] == "updating"
    assert upd["order_state"] == "pending"
    assert upd["order_id"] == row.id
    assert upd["authorized_by"] == "test_superadmin"
    assert upd["authorized_at"].endswith("Z") and upd["expires_at"].endswith("Z")
    assert upd["offer"] is None
    other = nodes["radius-c"]["update"]
    assert other["offer"] is None
    assert "radius-b" in other["blocked_reason"]


async def test_expiry_is_computed_on_read(async_client, admin_token, test_db, ready):
    test_db.add(order("radius-b", expires_in=-1))
    await test_db.commit()

    _, nodes = await get_nodes(async_client, admin_token)

    upd = nodes["radius-b"]["update"]
    assert upd["state"] == "expired"
    assert upd["order_state"] == "expired"
    assert upd["offer"]["version"] == "1.13.0"  # offered again
    assert (await orders(test_db))[0].state == "pending"  # nothing written on read


@pytest.mark.parametrize(
    "stored, shown",
    [
        ("cancelled", "cancelled"),
        ("failed", "failed"),
        ("rolled_back", "rolled back"),
        ("succeeded", "updated"),
        ("running", "updating"),
    ],
)
async def test_nodes_show_the_latest_order_state(async_client, admin_token, test_db, ready, stored, shown):
    test_db.add(order("radius-b", state=stored))
    await test_db.commit()

    _, nodes = await get_nodes(async_client, admin_token)

    assert nodes["radius-b"]["update"]["state"] == shown
    assert nodes["radius-b"]["update"]["order_state"] == stored


async def test_an_order_for_an_older_target_is_ignored(async_client, admin_token, test_db, ready):
    test_db.add(order("radius-b", state="failed", version="1.12.5"))
    await test_db.commit()

    _, nodes = await get_nodes(async_client, admin_token)

    assert nodes["radius-b"]["update"]["state"] == "update available"


async def test_a_replica_without_a_deployment_record_has_the_reason(async_client, admin_token, test_db, ready):
    await test_db.execute(delete(Deployment))
    await test_db.commit()

    _, nodes = await get_nodes(async_client, admin_token)

    upd = nodes["radius-b"]["update"]
    assert upd["offer"] is None
    assert "scripts/deploy/deploy.sh" in upd["blocked_reason"]


async def test_nodes_without_primary_health_row(async_client, admin_token, test_db):
    test_db.add_all([hb("radius-a", "primary", "1.13.0"), hb("radius-b", "replica", "1.12.0")])
    await test_db.commit()

    body, nodes = await get_nodes(async_client, admin_token)

    assert body["primary_health"]["healthy_since"] is None
    assert body["primary_health"]["healthy_seconds"] is None
    assert nodes["radius-b"]["update"]["offer"] is None


# ---------------------------------------- snapshot before the lock (#251) ---
#
# On MariaDB (REPEATABLE READ) the request's first plain read, the token's
# admin_users lookup, fixes the transaction snapshot. A FOR UPDATE taken later
# waits for the lock but plain reads after it still see that old snapshot, so
# a second concurrent authorization would not see the first one's order. The
# handlers must end the authentication transaction before taking the lock.
# SQLite has no row locks, so the tests check the statement order instead.


def _record(test_engine):
    from sqlalchemy import event

    log = []
    sync = test_engine.sync_engine

    def on_sql(conn, cursor, statement, *args):
        log.append(("sql", " ".join(statement.split())))

    def on_end(conn):
        log.append(("end", ""))

    event.listen(sync, "before_cursor_execute", on_sql)
    event.listen(sync, "rollback", on_end)
    event.listen(sync, "commit", on_end)

    def stop():
        event.remove(sync, "before_cursor_execute", on_sql)
        event.remove(sync, "rollback", on_end)
        event.remove(sync, "commit", on_end)

    return log, stop


def _first(log, needle, start=0):
    for i in range(start, len(log)):
        if log[i][0] == "sql" and needle in log[i][1]:
            return i
    raise AssertionError(f"no statement with {needle!r}: {log}")


async def test_authorize_ends_the_auth_transaction_before_taking_the_lock(
    async_client, superadmin_token, ready, test_engine
):
    log, stop = _record(test_engine)
    try:
        resp = await authorize(async_client, superadmin_token)
    finally:
        stop()
    assert resp.status_code == 201, resp.text
    auth = _first(log, "FROM admin_users")
    lock = _first(log, "FROM primary_health", auth)
    assert any(kind == "end" for kind, _ in log[auth:lock]), log[auth:lock + 1]
    # Every read the rules use comes after the lock.
    assert _first(log, "FROM update_orders", auth) > lock


async def test_cancel_ends_the_auth_transaction_before_reading_the_order(
    async_client, superadmin_token, ready, test_engine
):
    order_id = (await authorize(async_client, superadmin_token)).json()["id"]
    log, stop = _record(test_engine)
    try:
        resp = await async_client.post(
            f"/nodes/update-orders/{order_id}/cancel",
            json={"password": PASSWORD},
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
    finally:
        stop()
    assert resp.status_code == 200, resp.text
    auth = _first(log, "FROM admin_users")
    read = _first(log, "FROM update_orders", auth)
    assert any(kind == "end" for kind, _ in log[auth:read]), log[auth:read + 1]
