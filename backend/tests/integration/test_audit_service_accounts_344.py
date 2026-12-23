"""Logins of service accounts are listed apart from those of people (#344)."""

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.models import RadPostAuth, RadUserGroup
from app.services.device_access import SERVICE_ACCOUNT_GROUP

NAS = "203.0.113.44"
LOGINS = [
    ("t344-person", "Access-Accept"),
    ("t344-person", "Access-Reject"),
    ("t344-service", "Access-Accept"),
    ("t344-service", "Access-Reject"),
    ("t344-unknown", "Access-Reject"),
    ("", "Access-Reject"),
]


@pytest.fixture
async def logins(test_engine):
    maker = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def wipe():
        async with maker() as db:
            await db.execute(delete(RadPostAuth).where(RadPostAuth.nas_ip_address == NAS))
            await db.execute(delete(RadUserGroup).where(RadUserGroup.username.like("t344-%")))
            await db.commit()

    await wipe()
    async with maker() as db:
        db.add_all(RadPostAuth(username=u, reply=r, nas_ip_address=NAS) for u, r in LOGINS)
        db.add_all([
            RadUserGroup(username="t344-person", groupname="t344-people"),
            # A service account can be in other groups too.
            RadUserGroup(username="t344-service", groupname="t344-people"),
            RadUserGroup(username="t344-service", groupname=SERVICE_ACCOUNT_GROUP),
        ])
        await db.commit()
    yield maker
    await wipe()


async def listed(client, token, **params):
    resp = await client.get(
        "/audit/access", headers={"Authorization": f"Bearer {token}"}, params={"nas_ip": NAS, **params}
    )
    assert resp.status_code == 200, resp.text
    return sorted((r["username"], r["reply"]) for r in resp.json())


async def test_each_login_is_in_exactly_one_list(async_client, admin_token, logins):
    people = await listed(async_client, admin_token, accounts="people")
    service = await listed(async_client, admin_token, accounts="service")
    assert service == [("t344-service", "Access-Accept"), ("t344-service", "Access-Reject")]
    assert sorted(people + service) == sorted(LOGINS)


async def test_without_the_parameter_every_login_is_listed(async_client, admin_token, logins):
    assert await listed(async_client, admin_token) == sorted(LOGINS)


async def test_search_and_pages_apply_within_the_list(async_client, admin_token, logins):
    assert await listed(async_client, admin_token, accounts="service", search="accept") == [
        ("t344-service", "Access-Accept")
    ]
    assert await listed(async_client, admin_token, accounts="service", search="person") == []
    pages = [await listed(async_client, admin_token, accounts="people", skip=n, limit=1) for n in range(5)]
    assert [len(p) for p in pages] == [1, 1, 1, 1, 0]


async def test_a_removed_account_goes_back_to_people(async_client, admin_token, logins):
    async with logins() as db:
        await db.execute(delete(RadUserGroup).where(RadUserGroup.groupname == SERVICE_ACCOUNT_GROUP,
                                                    RadUserGroup.username == "t344-service"))
        await db.commit()
    assert await listed(async_client, admin_token, accounts="service") == []
    assert await listed(async_client, admin_token, accounts="people") == sorted(LOGINS)


async def test_an_unknown_value_is_rejected(async_client, admin_token):
    resp = await async_client.get(
        "/audit/access?accounts=robots", headers={"Authorization": f"Bearer {admin_token}"}
    )
    assert resp.status_code == 422
