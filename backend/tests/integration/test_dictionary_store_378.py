"""Dictionaries stored in the database for every node (#378)."""

import pytest
from sqlalchemy import delete, select

from app.core.limiter import limiter
from app.models.models import RadiusDictionary
from app.services import dictionary_store as store
from app.services.dictionary_loader import dictionary_service

CONTENT = "VENDOR Zrtest 64999\nBEGIN-VENDOR Zrtest\nATTRIBUTE Zr-Level 1 integer\nEND-VENDOR Zrtest\n"


@pytest.fixture(autouse=True)
async def _no_rows(test_db, monkeypatch):
    # The panel allows 10 changes per minute; these tests make more.
    monkeypatch.setattr(limiter, "enabled", False)
    await test_db.execute(delete(RadiusDictionary))
    await test_db.commit()
    yield
    await test_db.execute(delete(RadiusDictionary))
    await test_db.commit()


async def _rows(db):
    await db.commit()
    result = await db.execute(
        select(RadiusDictionary.filename, RadiusDictionary.content)
    )
    return dict(result.all())


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


async def _upload(client, token, name, content=CONTENT):
    return await client.post(
        "/dictionary/upload",
        headers=_auth(token),
        files={"file": (name, content.encode(), "text/plain")},
    )


async def test_every_change_of_the_panel_is_stored(async_client, admin_token, test_db):
    headers = _auth(admin_token)
    assert (await _upload(async_client, admin_token, "dictionary.zr")).status_code == 200
    assert (await _rows(test_db))["dictionary.zr"] == CONTENT

    edited = CONTENT.replace("Zr-Level", "Zr-Access")
    resp = await async_client.put(
        "/dictionary/content/dictionary.zr", headers=headers, json={"content": edited}
    )
    assert resp.status_code == 200
    assert (await _rows(test_db))["dictionary.zr"] == edited

    resp = await async_client.post(
        "/dictionary/rename?old_name=dictionary.zr&new_name=dictionary.zr2", headers=headers
    )
    assert resp.status_code == 200
    rows = await _rows(test_db)
    assert rows["dictionary.zr"] is None and rows["dictionary.zr2"] == edited

    resp = await async_client.delete("/dictionary/dictionary.zr2", headers=headers)
    assert resp.status_code == 200
    assert (await _rows(test_db))["dictionary.zr2"] is None
    files = (await async_client.get("/dictionary/files", headers=headers)).json()
    assert "zr2" not in str(files)


async def test_changing_a_shipped_file_never_touches_the_git_tree(async_client, admin_token, test_db):
    shipped = store.RELEASE_DIR / "dictionary.cisco"
    before = shipped.read_bytes()
    text = shipped.read_text() + "# edited\n"
    headers = _auth(admin_token)
    resp = await async_client.put(
        "/dictionary/content/dictionary.cisco", headers=headers, json={"content": text}
    )
    assert resp.status_code == 200
    assert (await _rows(test_db))["dictionary.cisco"] == text
    assert (await async_client.delete("/dictionary/dictionary.cisco", headers=headers)).status_code == 200
    assert shipped.read_bytes() == before
    assert "dictionary.cisco" not in await store.effective_set(test_db)


async def test_an_uploaded_file_is_also_kept_for_a_rollback(async_client, admin_token):
    await _upload(async_client, admin_token, "dictionary.zr")
    assert (store.RELEASE_DIR / "dictionary.zr").read_text() == CONTENT
    await async_client.delete("/dictionary/dictionary.zr", headers=_auth(admin_token))
    assert not (store.RELEASE_DIR / "dictionary.zr").exists()


async def test_a_rejected_upload_changes_nothing(async_client, admin_token, test_db):
    resp = await _upload(async_client, admin_token, "dictionary.bad", "ATTRIBUTE nonsense\n")
    assert resp.status_code == 400
    assert "dictionary.bad" not in await _rows(test_db)
    assert not (store.ACTIVE_DIR / "dictionary.bad").exists()


async def test_uploaded_files_are_imported_once_and_shipped_ones_never(test_db):
    (store.RELEASE_DIR / "dictionary.epmp").write_text(CONTENT)
    assert await store.import_uploaded(test_db) == ["dictionary.epmp"]
    assert set(await _rows(test_db)) == {"dictionary.epmp"}
    assert await store.import_uploaded(test_db) == []


async def test_a_deleted_dictionary_does_not_come_back_from_its_file(test_db):
    # A promoted node can still have a file copied there by hand.
    (store.RELEASE_DIR / "dictionary.epmp").write_text(CONTENT)
    await store.remove(test_db, "dictionary.epmp")
    await test_db.commit()
    assert await store.import_uploaded(test_db) == []
    assert "dictionary.epmp" not in await store.effective_set(test_db)


async def test_refresh_rebuilds_the_files_the_panel_reads(test_db):
    store.ACTIVE_DIR.mkdir(exist_ok=True)
    (store.ACTIVE_DIR / "dictionary.stale").write_text("x")
    await store._put(test_db, "dictionary.zr", CONTENT)
    await test_db.commit()
    await store.refresh(test_db)
    names = {p.name for p in store.ACTIVE_DIR.iterdir()}
    assert "dictionary.zr" in names and "dictionary.stale" not in names
    assert dictionary_service.dict_dir == str(store.ACTIVE_DIR)


def test_the_shipped_list_matches_git():
    import subprocess
    from pathlib import Path

    backend = Path(__file__).resolve().parents[2]
    out = subprocess.run(
        ["git", "ls-files", "dictionaries"], cwd=backend, capture_output=True, text=True
    )
    if out.returncode or not out.stdout:
        pytest.skip("not a Git checkout")
    tracked = {Path(p).name for p in out.stdout.split()} - {".gitkeep"}
    assert tracked == store.SHIPPED


@pytest.mark.parametrize("name", [".hidden", "a b", "x" * 201])
async def test_a_name_that_freeradius_cannot_include_is_rejected(async_client, admin_token, name):
    assert (await _upload(async_client, admin_token, name)).status_code == 400
    await _upload(async_client, admin_token, "dictionary.zr")
    resp = await async_client.post(
        "/dictionary/rename",
        params={"old_name": "dictionary.zr", "new_name": name},
        headers=_auth(admin_token),
    )
    assert resp.status_code == 400


async def test_an_existing_long_name_does_not_block_the_panel(async_client, admin_token, test_db):
    name = "x" * 252
    await store._put(test_db, name, "# long\n")
    await test_db.commit()
    headers = _auth(admin_token)
    assert (await async_client.delete(f"/dictionary/{name}", headers=headers)).status_code == 200


async def test_simultaneous_changes_are_all_kept(async_client, admin_token, test_db):
    import asyncio

    contents = {
        f"dictionary.zr{i}": CONTENT.replace("64999", str(64990 + i)).replace("Zrtest", f"Zrtest{i}").replace("Zr-Level", f"Zr{i}-Level")
        for i in range(4)
    }
    done = await asyncio.gather(
        *(_upload(async_client, admin_token, n, c) for n, c in contents.items())
    )
    assert [r.status_code for r in done] == [200] * 4
    assert await _rows(test_db) == contents
    assert contents.keys() <= {p.name for p in store.ACTIVE_DIR.iterdir()}
    assert contents.keys() <= {p.name for p in store.RELEASE_DIR.iterdir()}
