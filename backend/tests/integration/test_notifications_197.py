"""Notifications API (#197): admin-only list, unread count and global ack."""

from __future__ import annotations

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.models import Notification


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def three(test_engine) -> list[int]:
    """Three notifications, oldest first: info, warning, error."""
    maker = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as db:
        await db.execute(delete(Notification))
        notes = [
            Notification(level=level, source="backup", title=title, message="m", dedup_key=f"k{i}")
            for i, (level, title) in enumerate(
                [("info", "first"), ("warning", "second"), ("error", "third")]
            )
        ]
        for n in notes:
            db.add(n)
            await db.flush()  # distinct ids in insertion order
        await db.commit()
        return [n.id for n in notes]


async def test_list_is_newest_first_with_total(async_client, admin_token, three):
    resp = await async_client.get("/notifications", headers=auth(admin_token))

    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 3
    assert [n["title"] for n in body["items"]] == ["third", "second", "first"]
    first = body["items"][0]
    assert set(first) >= {"id", "created_at", "level", "source", "title", "message", "acked_at", "acked_by"}


async def test_list_is_paginated(async_client, admin_token, three):
    resp = await async_client.get("/notifications?skip=1&limit=1", headers=auth(admin_token))

    body = resp.json()
    assert body["total"] == 3
    assert [n["title"] for n in body["items"]] == ["second"]


async def test_ack_marks_it_read_for_everyone_and_records_who(async_client, admin_token, superadmin_token, three):
    resp = await async_client.post(f"/notifications/{three[0]}/ack", headers=auth(admin_token))

    assert resp.status_code == 200
    assert resp.json()["acked_by"] == "test_admin"
    assert resp.json()["acked_at"] is not None
    # Another admin sees it read too.
    count = await async_client.get("/notifications/unread-count", headers=auth(superadmin_token))
    assert count.json() == {"unread": 2}
    unread = await async_client.get("/notifications?unread=true", headers=auth(superadmin_token))
    assert [n["title"] for n in unread.json()["items"]] == ["third", "second"]
    assert unread.json()["total"] == 2


async def test_ack_keeps_the_first_acknowledgement(async_client, admin_token, superadmin_token, three):
    await async_client.post(f"/notifications/{three[0]}/ack", headers=auth(admin_token))

    resp = await async_client.post(f"/notifications/{three[0]}/ack", headers=auth(superadmin_token))

    assert resp.json()["acked_by"] == "test_admin"


async def test_ack_of_an_unknown_notification_is_404(async_client, admin_token, three):
    resp = await async_client.post("/notifications/999999/ack", headers=auth(admin_token))
    assert resp.status_code == 404


async def test_ack_all_marks_every_unread_one(async_client, superadmin_token, three):
    resp = await async_client.post("/notifications/ack-all", headers=auth(superadmin_token))

    assert resp.status_code == 200
    assert resp.json() == {"acked": 3}
    count = await async_client.get("/notifications/unread-count", headers=auth(superadmin_token))
    assert count.json() == {"unread": 0}
    items = (await async_client.get("/notifications", headers=auth(superadmin_token))).json()["items"]
    assert all(n["acked_by"] == "test_superadmin" for n in items)  # read items stay listed


@pytest.mark.parametrize("token", ["helpdesk_token", "auditor_token", "readonly_token"])
@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/notifications"),
        ("get", "/notifications/unread-count"),
        ("post", "/notifications/1/ack"),
        ("post", "/notifications/ack-all"),
    ],
)
async def test_only_admins_can_use_notifications(async_client, request, token, method, path, three):
    resp = await getattr(async_client, method)(path, headers=auth(request.getfixturevalue(token)))
    assert resp.status_code == 403
