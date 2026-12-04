"""
Integration tests: /audit/access reports which RADIUS node logged each
authentication (HA epic, node identity).
"""

from sqlalchemy import insert, select

from app.models.models import RadPostAuth

_USER = "node-identity-probe"


async def _add_postauth(db, username, node_name):
    await db.execute(
        insert(RadPostAuth).values(
            username=username,
            pass_="[REDACTED]",
            reply="Access-Accept",
            nas_ip_address="203.0.113.51",
            node_name=node_name,
        )
    )
    await db.commit()


async def test_access_log_includes_the_node(async_client, superadmin_token, test_db):
    present = await test_db.execute(
        select(RadPostAuth.id).where(RadPostAuth.username.like(f"{_USER}%"))
    )
    if not present.first():
        await _add_postauth(test_db, f"{_USER}-a", "radius-a")
        await _add_postauth(test_db, f"{_USER}-none", None)

    resp = await async_client.get(
        f"/audit/access?search={_USER}",
        headers={"Authorization": f"Bearer {superadmin_token}"},
    )
    assert resp.status_code == 200
    nodes = {row["username"]: row["node_name"] for row in resp.json()}
    assert nodes == {f"{_USER}-a": "radius-a", f"{_USER}-none": None}
