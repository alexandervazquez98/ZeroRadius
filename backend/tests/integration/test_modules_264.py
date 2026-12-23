"""Optional modules (#264): list, toggle (superadmin + audit) and route gating."""

from __future__ import annotations

import json

import pytest
from fastapi import APIRouter, FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.models import AppAuditLog, Module
from app.services.modules import MODULES, require_module

KEYS = ["device_access", "config_backup", "credential_rotation", "change_control", "compliance"]


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def clean_modules(test_engine):
    maker = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as db:
        await db.execute(delete(Module))
        await db.commit()
    yield maker
    async with maker() as db:
        await db.execute(delete(Module))
        await db.commit()


async def enable_config_backup(maker):
    """What compliance requires (#273)."""
    async with maker() as db:
        db.add(Module(key="config_backup", enabled=True, updated_by="x"))
        await db.commit()


async def test_every_module_is_disabled_by_default(async_client, readonly_token, clean_modules):
    resp = await async_client.get("/modules", headers=auth(readonly_token))

    assert resp.status_code == 200
    body = resp.json()
    assert [m["key"] for m in body] == KEYS
    assert all(m["enabled"] is False for m in body)
    assert all(m["name"] and m["description"] for m in body)


async def test_list_requires_authentication(async_client, clean_modules):
    resp = await async_client.get("/modules")

    assert resp.status_code == 401


async def test_superadmin_enables_a_module_and_it_is_audited(
    async_client, superadmin_token, clean_modules
):
    await enable_config_backup(clean_modules)
    resp = await async_client.put(
        "/modules/compliance", json={"enabled": True}, headers=auth(superadmin_token)
    )

    assert resp.status_code == 200
    assert resp.json()["key"] == "compliance"
    assert resp.json()["enabled"] is True
    listed = (await async_client.get("/modules", headers=auth(superadmin_token))).json()
    assert {m["key"]: m["enabled"] for m in listed}["compliance"] is True

    async with clean_modules() as db:
        row = await db.get(Module, "compliance")
        assert row.enabled is True
        assert row.updated_by == "test_superadmin"
        entry = (
            await db.execute(
                select(AppAuditLog)
                .where(AppAuditLog.table_affected == "modules")
                .order_by(AppAuditLog.id.desc())
            )
        ).scalars().first()
    assert entry.admin_user == "test_superadmin"
    assert entry.target_user == "compliance"
    assert entry.action == "module_enable"
    assert json.loads(entry.old_value) == {"enabled": False}
    assert json.loads(entry.new_value) == {"enabled": True}


async def test_disabling_records_old_and_new_state(async_client, superadmin_token, clean_modules):
    await enable_config_backup(clean_modules)
    await async_client.put(
        "/modules/compliance", json={"enabled": True}, headers=auth(superadmin_token)
    )

    resp = await async_client.put(
        "/modules/compliance", json={"enabled": False}, headers=auth(superadmin_token)
    )

    assert resp.status_code == 200
    assert resp.json()["enabled"] is False
    async with clean_modules() as db:
        entry = (
            await db.execute(
                select(AppAuditLog)
                .where(AppAuditLog.table_affected == "modules")
                .order_by(AppAuditLog.id.desc())
            )
        ).scalars().first()
    assert entry.action == "module_disable"
    assert json.loads(entry.old_value) == {"enabled": True}
    assert json.loads(entry.new_value) == {"enabled": False}


@pytest.mark.parametrize("token", ["admin_token", "helpdesk_token", "auditor_token", "readonly_token"])
async def test_only_superadmin_can_toggle(async_client, clean_modules, request, token):
    resp = await async_client.put(
        "/modules/compliance", json={"enabled": True}, headers=auth(request.getfixturevalue(token))
    )

    assert resp.status_code == 403
    async with clean_modules() as db:
        assert await db.get(Module, "compliance") is None


async def test_unknown_module_is_404(async_client, superadmin_token, clean_modules):
    resp = await async_client.put(
        "/modules/nope", json={"enabled": True}, headers=auth(superadmin_token)
    )

    assert resp.status_code == 404


async def test_disabled_module_routes_return_404(test_engine, clean_modules):
    """A route guarded by require_module answers 404 until the module is enabled."""
    from app.db.session import get_db

    router = APIRouter(prefix="/probe", dependencies=[require_module("compliance")])

    @router.get("")
    async def probe():
        return {"ok": True}

    app = FastAPI()
    app.include_router(router)

    async def override_get_db():
        async with clean_modules() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        disabled = await client.get("/probe")
        async with clean_modules() as db:
            db.add(Module(key="compliance", enabled=True, updated_by="x"))
            await db.commit()
        enabled = await client.get("/probe")

    assert disabled.status_code == 404
    assert disabled.json() == {"detail": "Not Found"}
    assert enabled.status_code == 200


def test_require_module_rejects_unknown_keys():
    with pytest.raises(KeyError):
        require_module("nope")


def test_registry_order_matches_the_listing():
    assert list(MODULES) == KEYS
