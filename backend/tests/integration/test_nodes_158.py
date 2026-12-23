"""Integration tests: GET /nodes (#158)."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import delete

from app.models.models import NodeHeartbeat


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def _seed(db, *rows):
    await db.execute(delete(NodeHeartbeat))
    for r in rows:
        db.add(r)
    await db.commit()


def _hb(name, role, age=5, **kw):
    sent = _utcnow() - timedelta(seconds=age)
    return NodeHeartbeat(
        node_name=name,
        node_role=role,
        sent_at=sent,
        received_at=sent,
        first_seen_at=sent - timedelta(days=1),
        replication_lag_seconds=kw.get("lag"),
        queue_backlog=kw.get("backlog", 0),
        status_server=kw.get("ss", "ok"),
        app_version=kw.get("version"),
    )


async def test_admin_lists_nodes_with_status(async_client, admin_token, test_db):
    await _seed(
        test_db,
        _hb("radius-b", "replica", lag=90),
        _hb("radius-a", "primary"),
        _hb("radius-c", "replica", age=600),
    )
    resp = await async_client.get(
        "/nodes", headers={"Authorization": f"Bearer {admin_token}"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert [n["node_name"] for n in body["nodes"]] == [
        "radius-a",
        "radius-b",
        "radius-c",
    ]
    by_name = {n["node_name"]: n for n in body["nodes"]}
    assert by_name["radius-a"]["status"] == "green"
    assert by_name["radius-b"]["status"] == "yellow"
    assert by_name["radius-b"]["reasons"] == ["replication lag 90 s"]
    assert by_name["radius-c"]["status"] == "red"
    assert by_name["radius-a"]["sent_at"].endswith("Z")
    assert body["thresholds"] == {
        "stale_seconds": 180,
        "lag_warn_seconds": 60,
        "backlog_warn": 100,
    }


async def test_nodes_report_version_and_drift(async_client, admin_token, test_db):
    # #249
    await _seed(
        test_db,
        _hb("radius-a", "primary", version="1.12.0"),
        _hb("radius-b", "replica", version="1.11.1"),
    )
    resp = await async_client.get(
        "/nodes", headers={"Authorization": f"Bearer {admin_token}"}
    )
    assert resp.status_code == 200
    by_name = {n["node_name"]: n for n in resp.json()["nodes"]}
    assert by_name["radius-a"]["version"] == "1.12.0"
    assert by_name["radius-b"]["version"] == "1.11.1"
    assert by_name["radius-b"]["status"] == "yellow"
    assert by_name["radius-b"]["reasons"] == ["version 1.11.1 differs from primary 1.12.0"]


async def test_superadmin_gets_empty_list_without_heartbeats(
    async_client, superadmin_token, test_db
):
    await _seed(test_db)
    resp = await async_client.get(
        "/nodes", headers={"Authorization": f"Bearer {superadmin_token}"}
    )
    assert resp.status_code == 200
    assert resp.json()["nodes"] == []


async def test_helpdesk_is_forbidden(async_client, helpdesk_token):
    resp = await async_client.get(
        "/nodes", headers={"Authorization": f"Bearer {helpdesk_token}"}
    )
    assert resp.status_code == 403


async def test_anonymous_is_rejected(async_client):
    resp = await async_client.get("/nodes")
    assert resp.status_code in (401, 403)


async def test_write_beacon_upserts_row_one(test_db):
    from sqlalchemy import select

    from app.models.models import HaBeacon
    from app.services.node_status import write_beacon

    await test_db.execute(delete(HaBeacon))
    await test_db.commit()

    await write_beacon(test_db)
    await write_beacon(test_db)

    rows = (await test_db.execute(select(HaBeacon))).scalars().all()
    assert [r.id for r in rows] == [1]
    assert abs((_utcnow() - rows[0].beat_at).total_seconds()) < 5


async def test_nodes_report_their_backups(async_client, admin_token, test_db):
    # #335
    taken = int((datetime.now(timezone.utc) - timedelta(minutes=2)).timestamp())
    node_b = _hb("radius-b", "replica", lag=1)
    node_b.backup_report = f"1:1:{taken}:2048:1:{taken}:1000000"
    await _seed(test_db, node_b, _hb("radius-c", "replica", lag=1))
    resp = await async_client.get(
        "/nodes", headers={"Authorization": f"Bearer {admin_token}"}
    )
    assert resp.status_code == 200
    by_name = {n["node_name"]: n["backup"] for n in resp.json()["nodes"]}
    assert by_name["radius-b"]["alert"] is False
    assert by_name["radius-b"]["last_full_size_bytes"] == 2048
    assert by_name["radius-b"]["free_bytes"] == 1000000
    assert by_name["radius-c"] is None
