"""Update agent reports (#252): the primary applies the replica's reported
update state with conditional UPDATEs, and GET /nodes exposes the last report."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, select

from app.models.models import NodeHeartbeat, UpdateOrder
from app.services.update_orders import apply_update_reports

SHA = "a" * 40


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def hb(name, order_id=None, state=None):
    sent = now() - timedelta(seconds=5)
    return NodeHeartbeat(
        node_name=name,
        node_role="replica",
        sent_at=sent,
        received_at=sent,
        first_seen_at=sent - timedelta(days=1),
        replication_lag_seconds=None,
        queue_backlog=0,
        status_server="ok",
        app_version="1.12.0",
        update_order_id=order_id,
        update_state=state,
    )


def order(node="radius-b", state="pending", expires_in=29, updated_ago=1):
    t = now() - timedelta(minutes=updated_ago)
    return UpdateOrder(
        node_name=node,
        version="1.13.0",
        tag="v1.13.0",
        commit_sha=SHA,
        authorized_by="test_superadmin",
        authorized_at=t,
        expires_at=now() + timedelta(minutes=expires_in),
        state=state,
        updated_at=t,
    )


@pytest.fixture(autouse=True)
async def clean(test_db, monkeypatch):
    monkeypatch.delenv("UPDATE_RUNNING_TIMEOUT_MINUTES", raising=False)
    for model in (UpdateOrder, NodeHeartbeat):
        await test_db.execute(delete(model))
    await test_db.commit()


async def state_of(db, order_id):
    await db.rollback()
    return (await db.get(UpdateOrder, order_id, populate_existing=True)).state


async def run(db, report_node="radius-b", report_state=None, **order_kw):
    """One order, one heartbeat report about it; returns the order id."""
    o = order(**order_kw)
    db.add(o)
    await db.commit()
    db.add(hb(report_node, o.id, report_state))
    await db.commit()
    await apply_update_reports(db)
    return o.id


async def test_claim_moves_pending_to_running(test_db):
    oid = await run(test_db, report_state="claim")
    assert await state_of(test_db, oid) == "running"


async def test_claim_on_expired_pending_does_nothing(test_db):
    oid = await run(test_db, report_state="claim", expires_in=-1)
    assert await state_of(test_db, oid) == "pending"


async def test_claim_on_cancelled_does_nothing(test_db):
    oid = await run(test_db, report_state="claim", state="cancelled")
    assert await state_of(test_db, oid) == "cancelled"


async def test_report_from_another_node_does_nothing(test_db):
    oid = await run(test_db, report_node="radius-c", report_state="claim")
    assert await state_of(test_db, oid) == "pending"


@pytest.mark.parametrize("final", ["succeeded", "rolled_back"])
async def test_final_state_only_from_running(test_db, final):
    oid = await run(test_db, report_state=final, state="running")
    assert await state_of(test_db, oid) == final


@pytest.mark.parametrize("final", ["succeeded", "rolled_back"])
async def test_final_state_from_pending_does_nothing(test_db, final):
    oid = await run(test_db, report_state=final, state="pending")
    assert await state_of(test_db, oid) == "pending"


@pytest.mark.parametrize("start", ["pending", "running"])
async def test_failed_from_pending_and_running(test_db, start):
    oid = await run(test_db, report_state="failed", state=start)
    assert await state_of(test_db, oid) == "failed"


@pytest.mark.parametrize("end", ["cancelled", "succeeded"])
async def test_failed_does_not_touch_finished_orders(test_db, end):
    oid = await run(test_db, report_state="failed", state=end)
    assert await state_of(test_db, oid) == end


async def test_running_past_the_timeout_becomes_failed(test_db):
    o = order(state="running", updated_ago=121)
    test_db.add(o)
    await test_db.commit()
    await apply_update_reports(test_db)
    assert await state_of(test_db, o.id) == "failed"


async def test_recent_running_is_untouched(test_db):
    o = order(state="running", updated_ago=119)
    test_db.add(o)
    await test_db.commit()
    await apply_update_reports(test_db)
    assert await state_of(test_db, o.id) == "running"


async def test_running_timeout_is_configurable(test_db, monkeypatch):
    monkeypatch.setenv("UPDATE_RUNNING_TIMEOUT_MINUTES", "10")
    o = order(state="running", updated_ago=11)
    test_db.add(o)
    await test_db.commit()
    await apply_update_reports(test_db)
    assert await state_of(test_db, o.id) == "failed"


async def test_second_call_is_idempotent(test_db):
    oid = await run(test_db, report_state="claim")
    await test_db.rollback()
    before = (await test_db.get(UpdateOrder, oid, populate_existing=True)).updated_at
    await apply_update_reports(test_db)
    assert await state_of(test_db, oid) == "running"
    after = (await test_db.get(UpdateOrder, oid, populate_existing=True)).updated_at
    assert after == before


async def test_heartbeat_without_report_changes_nothing(test_db):
    test_db.add(hb("radius-b"))
    o = order()
    test_db.add(o)
    await test_db.commit()
    await apply_update_reports(test_db)
    assert await state_of(test_db, o.id) == "pending"


async def test_get_nodes_exposes_the_report(async_client, superadmin_token, test_db):
    test_db.add_all([hb("radius-b", 7, "claim"), hb("radius-c")])
    await test_db.commit()
    resp = await async_client.get(
        "/nodes", headers={"Authorization": f"Bearer {superadmin_token}"}
    )
    assert resp.status_code == 200
    by_name = {n["node_name"]: n for n in resp.json()["nodes"]}
    assert by_name["radius-b"]["update_report"] == {"order_id": 7, "state": "claim"}
    assert by_name["radius-c"]["update_report"] is None
