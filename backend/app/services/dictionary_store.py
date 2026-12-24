"""
Dictionaries changed in the panel, for every node (#378).

`backend/dictionaries/` holds the files of the release, tracked in Git. The panel
never changes those: what an operator uploads, edits, renames or deletes is a row
in `radius_dictionaries`, which replication carries to every node. A row wins
over the file with the same name; a row without content removes it. Each RADIUS
node builds the same set from its own files and its local database
(radius/dictionaries.pl).

The backend keeps the resulting files in ACTIVE_DIR, where `dictionary_service`
validates changes and reads the attributes.

Uploaded files (never the shipped ones) are also copied to the release directory,
so a rollback to a version that predates the table keeps them.
"""

import asyncio
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import RadiusDictionary
from app.services.dictionary_loader import dictionary_service

logger = logging.getLogger(__name__)

RELEASE_DIR = Path("dictionaries")
ACTIVE_DIR = Path("dictionaries_active")

# Files that ZeroRadius ships. Any other file of RELEASE_DIR was uploaded or
# copied there by an operator, and is imported into the database.
SHIPPED = frozenset(
    {"Cambium_450i", "dictionary.cisco", "dictionary.mikrotik", "test_small.dict"}
)


def _read_dir(directory: Path) -> dict[str, str]:
    if not directory.is_dir():
        return {}
    return {
        path.name: path.read_text(encoding="utf-8", errors="replace")
        for path in directory.iterdir()
        if path.is_file() and not path.name.startswith(".")
    }


def _write(path: Path, content: str) -> None:
    # newline="": the content stays byte for byte the one of the database.
    with tempfile.NamedTemporaryFile(
        "w", dir=path.parent, prefix=".", delete=False, encoding="utf-8", newline=""
    ) as handle:
        handle.write(content)
    os.chmod(handle.name, 0o644)
    os.replace(handle.name, path)


_change_lock = asyncio.Lock()


async def one_change_at_a_time():
    """Dependency: a change rebuilds ACTIVE_DIR, so two must not overlap."""
    async with _change_lock:
        yield


async def begin_change(db: AsyncSession) -> None:
    """Start from the current state of the database.

    The commit ends the transaction of the token lookup, whose snapshot can be
    older than the change of the previous request.
    """
    await db.commit()
    await refresh(db)


async def effective_set(db: AsyncSession) -> dict[str, str]:
    """Name -> content: the files of the release with the rows applied."""
    files = _read_dir(RELEASE_DIR)
    for row in (await db.execute(select(RadiusDictionary))).scalars():
        if row.content is None:
            files.pop(row.filename, None)
        else:
            files[row.filename] = row.content
    return files


async def refresh(db: AsyncSession) -> None:
    """Rebuild ACTIVE_DIR from the database and make the panel read from it."""
    files = await effective_set(db)
    ACTIVE_DIR.mkdir(exist_ok=True)
    for path in ACTIVE_DIR.iterdir():
        if path.is_file() and path.name not in files:
            path.unlink()
    for name, content in files.items():
        _write(ACTIVE_DIR / name, content)
    dictionary_service.dict_dir = str(ACTIVE_DIR)
    dictionary_service.load()


async def _put(db: AsyncSession, filename: str, content: Optional[str]) -> None:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    await db.merge(RadiusDictionary(filename=filename, content=content, updated_at=now))


async def import_uploaded(db: AsyncSession) -> list[str]:
    """Store the files of RELEASE_DIR that are not shipped and have no row yet."""
    known = set((await db.execute(select(RadiusDictionary.filename))).scalars())
    names = []
    for name, content in sorted(_read_dir(RELEASE_DIR).items()):
        if name not in SHIPPED and name not in known:
            await _put(db, name, content)
            names.append(name)
    if names:
        await db.commit()
        logger.info("Dictionaries stored in the database: %s", ", ".join(names))
    return names


async def save(db: AsyncSession, filename: str) -> None:
    """Add the file `dictionary_service` just wrote to the session (no commit)."""
    await _put(db, filename, dictionary_service.read_content(filename))


async def remove(db: AsyncSession, filename: str) -> None:
    """Add the removal of a dictionary to the session (no commit)."""
    await _put(db, filename, None)


def copy_for_rollback(filename: str) -> None:
    """Keep RELEASE_DIR like the panel for an uploaded file. Never fails."""
    if filename in SHIPPED:
        return
    target = RELEASE_DIR / filename
    try:
        source = Path(dictionary_service.dict_dir) / filename
        if source.is_file():
            _write(target, source.read_text(encoding="utf-8", errors="replace"))
        else:
            target.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Could not copy dictionary %s for a rollback: %s", filename, exc)


async def last_change(db: AsyncSession) -> Optional[datetime]:
    """When the panel last changed a dictionary, naive UTC."""
    return await db.scalar(select(func.max(RadiusDictionary.updated_at)))
