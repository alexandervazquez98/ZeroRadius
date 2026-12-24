"""Who made each configuration change: Automatic, User, Local account or Unknown (#359)."""

from __future__ import annotations

import pytest
from sqlalchemy import delete, func, select, update

from app.models.models import ConfigCommit, Module, RadCheck, RadUserGroup, SyslogEvent
from app.services import config_history
from app.services.device_access import SERVICE_ACCOUNT_GROUP
from tests.integration.test_change_control_272 import (  # noqa: F401 (fixtures)
    BASE, C1, C2, MIN, add_nas, auth, maker, now, on, store,
)
from tests.integration.test_config_history_269 import FakeRepo

AUTOMATIC = {"type": "automatic", "name": None}
LOCAL = {"type": "local", "name": None}
UNKNOWN = {"type": "unknown", "name": None}


def user(name):
    return {"type": "user", "name": name}


@pytest.fixture
async def accounts(maker):
    async def wipe():
        async with maker() as db:
            await db.execute(delete(RadCheck).where(RadCheck.username.like("t359-%")))
            await db.execute(delete(RadUserGroup).where(RadUserGroup.username.like("t359-%")))
            await db.commit()

    await wipe()
    async with maker() as db:
        for name in ("t359-svc", "t359-alex", "t359-maria"):
            db.add(RadCheck(username=name, attribute="Cleartext-Password", op=":=", value="x"))
        db.add(RadUserGroup(username="t359-svc", groupname=SERVICE_ACCOUNT_GROUP, priority=1000))
        await db.commit()
    yield
    await wipe()


@pytest.fixture
def repo(monkeypatch):
    fake = FakeRepo({BASE: (now() - 30 * MIN, "a\n")})
    monkeypatch.setattr(config_history, "repo", fake)
    return fake


async def say(maker, message, program="%SYS-5-CONFIG_I", ago=10 * MIN):
    async with maker() as db:
        next_id = (await db.execute(select(func.coalesce(func.max(SyslogEvent.id), 0)))).scalar() + 1
        db.add(SyslogEvent(id=next_id, received_at=now() - ago, device_ip="192.0.2.40", facility=23,
                           severity=5, program=program, message=message))
        await db.commit()


async def ios(maker, name, ago=10 * MIN):
    await say(maker, f"Configured from console by {name} on vty0 (192.0.2.9)", ago=ago)


async def stored(client, repo, nas_id, commit=C1):
    repo.versions[commit] = (now(), "b\n")
    await store(client, nas_id, commit)


async def history(client, token, nas_id, oid=C1):
    resp = await client.get(f"/config-backup/nas/{nas_id}/versions", headers=auth(token))
    assert resp.status_code == 200
    return next(v for v in resp.json()["versions"] if v["oid"] == oid)


async def listed(client, token, query=""):
    resp = await client.get(f"/changes/commits{query}", headers=auth(token))
    assert resp.status_code == 200
    return resp.json()


async def both_places(client, token, nas_id):
    [commit] = (await listed(client, token))["items"]
    version = await history(client, token, nas_id)
    return commit["authors"], version["authors"]


async def test_service_account_is_automatic(async_client, auditor_token, maker, on, accounts, repo):
    nas_id = await add_nas(maker)
    await ios(maker, "t359-svc")
    await stored(async_client, repo, nas_id)
    assert await both_places(async_client, auditor_token, nas_id) == ([AUTOMATIC], [AUTOMATIC])


async def test_radius_user_is_shown_by_name(async_client, auditor_token, maker, on, accounts, repo):
    nas_id = await add_nas(maker)
    await say(maker, "filter rule added by T359-Alex", program="system,info")
    await stored(async_client, repo, nas_id)
    expected = [user("t359-alex")]
    assert await both_places(async_client, auditor_token, nas_id) == (expected, expected)


async def test_a_version_shows_every_author_once(async_client, auditor_token, maker, on, accounts, repo):
    nas_id = await add_nas(maker)
    await ios(maker, "t359-svc", ago=14 * MIN)
    await ios(maker, "t359-alex", ago=13 * MIN)
    await ios(maker, "t359-svc", ago=12 * MIN)
    await say(maker, "Configured from vty by admin on 192.0.2.9@pts/0",
              program="%VSHD-5-VSHD_SYSLOG_CONFIG_I", ago=11 * MIN)
    await ios(maker, "other-local", ago=10 * MIN)
    await stored(async_client, repo, nas_id)
    expected = [AUTOMATIC, user("t359-alex"), LOCAL]
    assert await both_places(async_client, auditor_token, nas_id) == (expected, expected)


async def test_change_without_a_reported_user_is_unknown(async_client, auditor_token, maker, on, accounts, repo):
    nas_id = await add_nas(maker)
    await say(maker, "Configured from console by console")
    await stored(async_client, repo, nas_id)
    assert await both_places(async_client, auditor_token, nas_id) == ([UNKNOWN], [UNKNOWN])


async def test_change_without_a_message_is_unknown(async_client, auditor_token, maker, on, accounts, repo):
    nas_id = await add_nas(maker)
    await stored(async_client, repo, nas_id)
    assert await both_places(async_client, auditor_token, nas_id) == ([UNKNOWN], [UNKNOWN])


async def test_removing_the_account_later_keeps_the_stored_authors(
    async_client, auditor_token, maker, on, accounts, repo
):
    nas_id = await add_nas(maker)
    await ios(maker, "t359-svc", ago=12 * MIN)
    await ios(maker, "t359-alex")
    await stored(async_client, repo, nas_id)
    async with maker() as db:
        await db.execute(delete(RadUserGroup).where(RadUserGroup.username == "t359-svc"))
        await db.execute(delete(RadCheck).where(RadCheck.username.like("t359-%")))
        await db.commit()
    expected = [AUTOMATIC, user("t359-alex")]
    assert await both_places(async_client, auditor_token, nas_id) == (expected, expected)


async def test_row_without_stored_authors_is_classified_when_history_is_read(
    async_client, auditor_token, maker, on, accounts, repo
):
    nas_id = await add_nas(maker)
    await ios(maker, "t359-alex")
    await stored(async_client, repo, nas_id)
    async with maker() as db:  # a row stored before #359
        await db.execute(update(ConfigCommit).values(authors=None))
        await db.commit()
    assert await both_places(async_client, auditor_token, nas_id) == (None, [user("t359-alex")])
    assert (await listed(async_client, auditor_token, "?author=user"))["total"] == 0


async def test_history_classifies_without_change_control(async_client, auditor_token, maker, on, accounts, repo):
    nas_id = await add_nas(maker)
    async with maker() as db:
        await db.execute(update(Module).where(Module.key == "change_control").values(enabled=False))
        await db.commit()
    await ios(maker, "t359-svc")
    await stored(async_client, repo, nas_id)
    version = await history(async_client, auditor_token, nas_id)
    assert version["authors"] == [AUTOMATIC]
    assert set(version["changes"][0]) == {"received_at", "message"}


async def test_changes_can_be_filtered_by_automatic_or_user(async_client, auditor_token, maker, on, accounts, repo):
    # One NAS per change: each commit only reads the messages of its own NAS.
    ids = {}
    for n, (commit, names) in enumerate(
        [("1" * 40, ["t359-svc"]), ("2" * 40, ["t359-alex"]), ("3" * 40, ["t359-svc", "t359-maria"]),
         ("4" * 40, ["someone-local"])]
    ):
        ip = f"192.0.2.{60 + n}"
        nas_id = await add_nas(maker, ip, f"sw-{n}")
        async with maker() as db:
            for name in names:
                next_id = (await db.execute(select(func.coalesce(func.max(SyslogEvent.id), 0)))).scalar() + 1
                db.add(SyslogEvent(id=next_id, received_at=now() - 10 * MIN, device_ip=ip, facility=23,
                                   severity=5, program="%SYS-5-CONFIG_I",
                                   message=f"Configured from console by {name} on vty0"))
                await db.flush()
            await db.commit()
        await store(async_client, nas_id, commit)
        ids[commit[0]] = nas_id

    async def commits_of(query):
        body = await listed(async_client, auditor_token, query)
        return body["total"], sorted(c["commit"][0] for c in body["items"])

    assert await commits_of("?author=automatic") == (2, ["1", "3"])
    assert await commits_of("?author=user") == (2, ["2", "3"])
    assert (await commits_of("?author=user&limit=1"))[0] == 2
    assert await commits_of("?author=user&registered=true") == (0, [])
    assert (await commits_of(""))[0] == 4
    resp = await async_client.get("/changes/commits?author=robot", headers=auth(auditor_token))
    assert resp.status_code == 422
