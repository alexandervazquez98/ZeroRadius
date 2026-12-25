from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.routers import (
    users,
    nas,
    auth,
    groups,
    audit,
    dictionary,
    admin_users,
    access_policies,
    password_setup,
)
from app.routers import (
    system,
    sessions,
    nas_categories,
    syslog,
    network_segments,
    device_registry,
    circuits,
    nodes,
    metrics,
    notifications,
    modules,
    config_backup,
    change_control,
    compliance,
    device_access,
    ssh_host_keys,
    automation,
    credential_rotation,
    device_restarts,
)
from app.db.session import engine, Base
from app.core.limiter import limiter
from app.middleware.force_password_change import ForcePasswordChangeMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
import asyncio
import json
import logging
import os


class _JSONFormatter(logging.Formatter):
    @staticmethod
    def _to_jsonable(value, _depth: int = 0):
        if value is None or isinstance(value, (str, int, float, bool)):
            return value

        if _depth >= 4:
            try:
                return repr(value)
            except Exception:
                return "<unrepr-able>"

        if isinstance(value, (list, tuple)):
            return [_JSONFormatter._to_jsonable(v, _depth + 1) for v in value]
        if isinstance(value, (set, frozenset)):
            return [_JSONFormatter._to_jsonable(v, _depth + 1) for v in value]
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                try:
                    key = k if isinstance(k, str) else str(k)
                except Exception:
                    key = "<unstringable-key>"
                out[key] = _JSONFormatter._to_jsonable(v, _depth + 1)
            return out

        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")

        if isinstance(value, BaseException):
            return {
                "type": type(value).__name__,
                "message": str(value),
            }

        iso = getattr(value, "isoformat", None)
        if callable(iso):
            try:
                return iso()
            except Exception:
                pass

        try:
            return repr(value)
        except Exception:
            return "<unrepr-able>"

    def format(self, record: logging.LogRecord) -> str:
        payload: dict = {
            "timestamp": self.formatTime(record, self.datefmt),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        extra_skip = logging.LogRecord.__dict__.keys() | {
            "message",
            "asctime",
            "args",
            "exc_text",
            "stack_info",
            "exc_info",
        }
        for key, value in record.__dict__.items():
            if key not in extra_skip:
                payload[key] = self._to_jsonable(value)
        try:
            return json.dumps(payload)
        except Exception as exc:  # pragma: no cover
            fallback = {
                "timestamp": payload.get("timestamp"),
                "level": record.levelname,
                "logger": record.name,
                "message": payload.get("message"),
                "json_error": str(exc),
            }
            if record.exc_info:
                fallback["exc_info"] = payload.get("exc_info")
            return json.dumps(fallback)


class _SyslogIngestAccessFilter(logging.Filter):
    """Drop uvicorn access lines for successful POST /syslog/ingest.

    The syslog forwarder calls it continuously; failures (4xx/5xx) still log.
    uvicorn passes (client, method, path, http_version, status) as record.args.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if not isinstance(args, tuple) or len(args) != 5:
            return True
        _client, method, path, _version, status = args
        if method != "POST" or not str(path).startswith("/syslog/ingest"):
            return True
        try:
            return not 200 <= int(status) < 300
        except (TypeError, ValueError):
            return True


def _configure_logging() -> None:
    raw_log_level = os.getenv("LOG_LEVEL", "INFO").strip()
    if raw_log_level.isdigit():
        log_level = int(raw_log_level)
        invalid_log_level = None
    else:
        level = logging.getLevelName(raw_log_level.upper())
        if isinstance(level, int):
            log_level = level
            invalid_log_level = None
        else:
            log_level = logging.INFO
            invalid_log_level = raw_log_level
    handler = logging.StreamHandler()
    handler.setFormatter(_JSONFormatter())

    root_logger = logging.getLogger()
    root_logger.setLevel(log_level)
    root_logger.handlers = [handler]

    if invalid_log_level is not None:
        logging.getLogger(__name__).warning(
            "Invalid LOG_LEVEL=%r; falling back to INFO.",
            invalid_log_level,
        )

    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uv_logger = logging.getLogger(name)
        uv_logger.handlers = [handler]
        uv_logger.propagate = False
    logging.getLogger("uvicorn.access").addFilter(_SyslogIngestAccessFilter())


_configure_logging()

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# CORS — Restricted whitelist (Task 3.1 / 3.2 / 3.3 / 3.4)
# ---------------------------------------------------------------------------
_DEFAULT_DEV_ORIGINS = [
    "http://localhost:3009",
    "http://localhost:5173",
]


def _parse_allowed_origins() -> list[str]:
    """Parse ALLOWED_ORIGINS env var into a validated list of origins.

    - Reads comma-separated URLs from the ``ALLOWED_ORIGINS`` environment variable.
    - Falls back to dev-only localhost origins when the variable is not set.
    - Invalid entries (not starting with http:// or https://) are skipped with
      a warning instead of crashing the application.
    """
    raw = os.getenv("ALLOWED_ORIGINS", "").strip()
    if not raw:
        logger.warning(
            "ALLOWED_ORIGINS is not set — falling back to default development origins: %s",
            _DEFAULT_DEV_ORIGINS,
        )
        return list(_DEFAULT_DEV_ORIGINS)

    validated: list[str] = []
    for entry in raw.split(","):
        origin = entry.strip()
        if not origin:
            continue
        if not (origin.startswith("http://") or origin.startswith("https://")):
            logger.warning(
                "ALLOWED_ORIGINS: '%s' is not a valid URL (must start with http:// or https://) — skipping.",
                origin,
            )
            continue
        validated.append(origin)

    if not validated:
        logger.warning(
            "ALLOWED_ORIGINS contained no valid URLs — falling back to default development origins: %s",
            _DEFAULT_DEV_ORIGINS,
        )
        return list(_DEFAULT_DEV_ORIGINS)

    return validated


_disable_docs = os.getenv("DISABLE_DOCS", "false").lower() == "true"

# ---------------------------------------------------------------------------
# Startup validations — fail fast on dangerous configuration
# ---------------------------------------------------------------------------
_token_expire = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "30"))
if _token_expire > 1440:
    raise RuntimeError(
        f"ACCESS_TOKEN_EXPIRE_MINUTES={_token_expire} exceeds maximum allowed value of 1440 (24 hours). "
        "Reduce the token lifetime to improve security."
    )

app = FastAPI(
    title="FreeRADIUS Manager",
    version="1.30.0",
    redirect_slashes=False,
    docs_url=None if _disable_docs else "/docs",
    redoc_url=None if _disable_docs else "/redoc",
    openapi_url=None if _disable_docs else "/openapi.json",
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


# Validation errors of the credential vault routes (#265) must never echo the
# rejected value: it may be a password. Other routes keep FastAPI's default.
_NO_ECHO_PREFIXES = ("/device-access",)


async def _validation_error_handler(request, exc):
    from fastapi.exception_handlers import request_validation_exception_handler
    from fastapi.responses import JSONResponse
    from fastapi.encoders import jsonable_encoder

    if not request.url.path.startswith(_NO_ECHO_PREFIXES):
        return await request_validation_exception_handler(request, exc)
    errors = [
        {k: v for k, v in err.items() if k in ("type", "loc", "msg")}
        for err in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})


from fastapi.exceptions import RequestValidationError  # noqa: E402

app.add_exception_handler(RequestValidationError, _validation_error_handler)

_allowed_origins = _parse_allowed_origins()
logger.info(
    "CORS whitelist configured with %d origin(s): %s",
    len(_allowed_origins),
    _allowed_origins,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Requested-With"],
    # GET /nas returns the filtered total for pagination (NAS page).
    expose_headers=["X-Total-Count"],
)

app.add_middleware(ForcePasswordChangeMiddleware)


# ---------------------------------------------------------------------------
# Security Headers Middleware
# ---------------------------------------------------------------------------
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Add security headers to all responses."""

    async def dispatch(self, request: Request, call_next) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = (
            "camera=(), microphone=(), geolocation=()"
        )
        return response


app.add_middleware(SecurityHeadersMiddleware)


# ---------------------------------------------------------------------------
# Schema Validation and Auto-Migration (Task: db-schema-validation)
# ---------------------------------------------------------------------------


def _alembic_config():
    """Alembic config for in-process migrations.

    configure_logger=False keeps alembic/env.py from applying alembic.ini
    logging, which would replace this app's JSON logging and silence it.
    """
    import alembic.config

    cfg = alembic.config.Config("alembic.ini")
    cfg.attributes["configure_logger"] = False
    return cfg


async def run_pending_migrations() -> None:
    """Run alembic migrations, respecting DISABLE_AUTO_MIGRATE.

    Skips migration if DISABLE_AUTO_MIGRATE=true but still runs validation.

    Bootstrap path (issue #75): when the database was created from
    `database/init.sql` (which seeds every table but never stamps
    `alembic_version`), `alembic upgrade head` re-runs the whole chain
    and fails with `Duplicate column`. Detect an empty / missing
    `alembic_version` and stamp at head instead of upgrading — the
    schema created by init.sql already matches head.
    """
    if os.getenv("DISABLE_AUTO_MIGRATE", "").lower() == "true":
        logger.info("Auto-migration disabled via DISABLE_AUTO_MIGRATE=true — skipping alembic upgrade")
        return

    import alembic.config
    import alembic.command
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError, ProgrammingError

    cfg = _alembic_config()

    # Detect bootstrap path: alembic_version missing or empty.
    needs_stamp = False
    try:
        async with engine.begin() as conn:
            result = await conn.execute(
                text("SELECT version_num FROM alembic_version LIMIT 1")
            )
            current_version = result.scalar()
        needs_stamp = current_version is None
    except (OperationalError, ProgrammingError):
        # Table doesn't exist — pure init.sql path.
        needs_stamp = True

    try:
        if needs_stamp:
            logger.info(
                "alembic_version empty or missing — stamping at head "
                "(fresh DB from init.sql, schema already matches head)"
            )
            alembic.command.stamp(cfg, "head")
        else:
            alembic.command.upgrade(cfg, "head")
        logger.info("Alembic migrations applied successfully")
    except Exception as exc:
        logger.error("Alembic migration failed: %s", exc)
        raise


async def validate_and_migrate() -> None:
    """Run schema validation and auto-migration on startup.

    This function is called during FastAPI startup to ensure the database
    schema matches the SQLAlchemy models before accepting traffic.

    Fail-fast behavior:
    - If DISABLE_AUTO_MIGRATE=true: skip migration but still validate (fail on drift)
    - If auto-migration fails: exit with error
    - If schema drift detected after migration: exit with error
    """
    from app.db.schema_validator import validate_schema_drift
    from app.db.exceptions import KNOWN_EXCEPTIONS

    # Run pending migrations first (if not disabled)
    await run_pending_migrations()

    # Validate schema drift (always, even if migrations were skipped)
    try:
        drift_errors = await validate_schema_drift(engine, KNOWN_EXCEPTIONS)
        if drift_errors:
            error_msg = (
                "Schema drift detected — database schema does not match SQLAlchemy models:\n"
                + "\n".join(f"  - {err}" for err in drift_errors)
                + "\n\nPlease run Alembic migrations or update the database schema."
            )
            logger.error(error_msg)
            raise RuntimeError(error_msg)
        logger.info("Schema validation passed — no drift detected")
    except RuntimeError:
        # Re-raise RuntimeError for fail-fast behavior
        raise
    except Exception as exc:
        logger.error("Schema validation failed: %s", exc)
        raise RuntimeError(f"Schema validation failed: {exc}") from exc


# Startup event to create tables if they don't exist (useful for dev)
@app.on_event("startup")
async def startup():
    # Run schema validation and auto-migration (fail-fast on drift)
    # This runs BEFORE create_all to ensure schema is up-to-date
    try:
        await validate_and_migrate()
    except RuntimeError as exc:
        logger.error("Startup failed: %s", exc)
        import sys
        sys.exit(1)

    async with engine.begin() as conn:
        # In production, use Alembic for migrations
        await conn.run_sync(Base.metadata.create_all)

    # Initialize DB with default admin if not exists
    from app.db.session import SessionLocal
    from app.models.models import AdminUser
    from app.core.security import get_password_hash
    from sqlalchemy import select

    async with SessionLocal() as db:  # type: ignore[attr-defined]
        result = await db.execute(
            select(AdminUser).where(AdminUser.username == "admin")
        )
        user = result.scalars().first()
        if not user:
            # Create default admin user
            hashed_pw = get_password_hash("admin")
            new_admin = AdminUser(
                username="admin",
                hashed_password=hashed_pw,
                role="superadmin",
                force_password_change=1,  # Force change immediately
            )
            db.add(new_admin)
            await db.commit()
            print("Default admin user created.")

    # Dictionaries (#378): store the uploaded files and build the set in use.
    from app.services import dictionary_store

    try:
        async with SessionLocal() as db:  # type: ignore[attr-defined]
            await dictionary_store.import_uploaded(db)
            await dictionary_store.refresh(db)
    except Exception:
        # The panel still works, reading the files of the release.
        logger.exception("Could not prepare the dictionaries")


app.include_router(auth.router)
app.include_router(users.router)
app.include_router(password_setup.router)
app.include_router(nas.router)
app.include_router(groups.router)
app.include_router(audit.router)
app.include_router(dictionary.router)
app.include_router(admin_users.router)
app.include_router(system.router)
app.include_router(sessions.router)
app.include_router(nas_categories.router)
app.include_router(network_segments.router)
app.include_router(access_policies.router)
app.include_router(device_registry.router)
app.include_router(circuits.router)
app.include_router(nodes.router)
app.include_router(notifications.router)
app.include_router(metrics.router)
app.include_router(modules.router)
app.include_router(device_access.router)
app.include_router(config_backup.internal)
app.include_router(ssh_host_keys.internal)
app.include_router(config_backup.panel)
app.include_router(change_control.router)
app.include_router(compliance.router)
app.include_router(automation.router)
app.include_router(credential_rotation.router)


# ---------------------------------------------------------------------------
# Syslog Compliance API
# ---------------------------------------------------------------------------
app.include_router(syslog.router)
app.include_router(device_restarts.router)


# ---------------------------------------------------------------------------
# T33 — Background integrity hash job
# Runs every 60 seconds, backfilling integrity_hash for new radpostauth rows.
# ---------------------------------------------------------------------------

_integrity_task: asyncio.Task | None = None
_syslog_integrity_task: asyncio.Task | None = None


async def _integrity_hash_loop() -> None:
    """Periodic background task: backfill missing integrity hashes every 60 seconds."""
    from app.db.session import SessionLocal  # type: ignore[attr-defined]
    from app.services.integrity import backfill_hashes

    while True:
        try:
            async with SessionLocal() as db:  # type: ignore[attr-defined]
                count = await backfill_hashes(db, batch_size=500)
            if count > 0:
                logger.info(
                    "Background integrity job: hashed %d new radpostauth records.",
                    count,
                )
        except Exception as exc:  # pragma: no cover
            logger.error("Background integrity job error: %s", exc)

        await asyncio.sleep(60)


async def _syslog_integrity_loop() -> None:
    """Periodic background task: backfill missing syslog hashes every 60 seconds."""
    from app.db.session import SessionLocal  # type: ignore[attr-defined]
    from app.services.syslog_integrity import backfill_syslog_hashes

    while True:
        try:
            async with SessionLocal() as db:  # type: ignore[attr-defined]
                count = await backfill_syslog_hashes(db, batch_size=500)
            if count > 0:
                logger.info(
                    "Background syslog integrity job: hashed %d new syslog records.",
                    count,
                )
        except Exception as exc:  # pragma: no cover
            logger.error("Background syslog integrity job error: %s", exc)

        await asyncio.sleep(60)


_syslog_partition_task: asyncio.Task | None = None
_ha_beacon_task: asyncio.Task | None = None
_backup_watch_task: asyncio.Task | None = None
_module_supervisor_task: asyncio.Task | None = None
HA_BEACON_INTERVAL_SECONDS = 10
SYSLOG_PARTITION_INTERVAL_SECONDS = 24 * 60 * 60


async def _syslog_partition_loop() -> None:
    """Daily task: create upcoming syslog partitions and drop expired ones."""
    from app.db.session import SessionLocal  # type: ignore[attr-defined]
    from app.services.syslog_partitions import maintain_syslog_partitions

    while True:
        try:
            async with SessionLocal() as db:  # type: ignore[attr-defined]
                await maintain_syslog_partitions(db)
        except Exception as exc:  # pragma: no cover
            logger.error("Background syslog partition job error: %s", exc)

        await asyncio.sleep(SYSLOG_PARTITION_INTERVAL_SECONDS)


async def _ha_beacon_loop() -> None:
    """Primary only: rewrite ha_beacon every 10 s so replicas can measure lag (#158),
    and keep the primary_health soak clock (#251)."""
    from app.db.session import SessionLocal  # type: ignore[attr-defined]
    from app.services.node_status import write_beacon
    from app.services.update_orders import apply_update_reports, refresh_primary_health

    while True:
        try:
            async with SessionLocal() as db:  # type: ignore[attr-defined]
                await write_beacon(db)
        except Exception as exc:  # pragma: no cover
            logger.error("HA beacon job error: %s", exc)
        # Soak clock of the replica update orders (#251). Separate from the
        # beacon: a failure here must never delay ha_beacon.
        try:
            async with SessionLocal() as db:  # type: ignore[attr-defined]
                await refresh_primary_health(db)
        except Exception as exc:  # pragma: no cover
            logger.error("Primary health job error: %s", exc)
        # Reports of the replicas' update agents (#252), same isolation.
        try:
            async with SessionLocal() as db:  # type: ignore[attr-defined]
                await apply_update_reports(db)
        except Exception as exc:  # pragma: no cover
            logger.error("Update reports job error: %s", exc)

        await asyncio.sleep(HA_BEACON_INTERVAL_SECONDS)


async def _backup_watch_loop() -> None:
    """Primary only: turn backup runs and alerts into notifications (#197, #335)."""
    from sqlalchemy import select

    from app.db.session import SessionLocal  # type: ignore[attr-defined]
    from app.models.models import NodeHeartbeat
    from app.services.backup_status import get_backup_status
    from app.services.notifications import WATCH_INTERVAL_SECONDS, BackupWatcher
    from app.services.server_files import get_status

    watcher = BackupWatcher(SessionLocal)
    while True:
        try:
            # Blocking (file reads): run off the event loop.
            await watcher.check(await asyncio.to_thread(get_backup_status))
            async with SessionLocal() as db:  # type: ignore[attr-defined]
                rows = list((await db.execute(select(NodeHeartbeat))).scalars())
                files = await get_status(db)
            await watcher.check_nodes(rows)
            await watcher.check_server_files(files)
        except Exception as exc:  # pragma: no cover
            logger.error("Backup notification job error: %s", exc)

        await asyncio.sleep(WATCH_INTERVAL_SECONDS)


@app.on_event("startup")
async def start_background_jobs() -> None:
    """Start the integrity hash background loop on application startup."""
    global _integrity_task, _syslog_integrity_task, _syslog_partition_task
    global _ha_beacon_task, _backup_watch_task, _module_supervisor_task
    _integrity_task = asyncio.create_task(_integrity_hash_loop())
    logger.info("Background integrity hash job started.")
    # The syslog hash chain has one writer: the primary (#156). A backend
    # started on a replica by mistake must never append to it.
    if os.getenv("NODE_ROLE", "primary") == "primary":
        _syslog_integrity_task = asyncio.create_task(_syslog_integrity_loop())
        logger.info("Background syslog integrity hash job started.")
        # Replicas measure their replication lag against this row (#158).
        _ha_beacon_task = asyncio.create_task(_ha_beacon_loop())
        logger.info("Background HA beacon job started.")
        # The backup service runs only on the primary (#157).
        _backup_watch_task = asyncio.create_task(_backup_watch_loop())
        logger.info("Background backup notification job started.")
    else:
        logger.warning(
            "NODE_ROLE=%s: syslog hash chain job not started (only the primary appends to it).",
            os.getenv("NODE_ROLE"),
        )
    _syslog_partition_task = asyncio.create_task(_syslog_partition_loop())
    logger.info("Background syslog partition job started.")
    # Optional modules run their workers only on the primary (#264).
    from app.services.modules import run_supervisor, should_run_module_workers

    if should_run_module_workers():
        from app.db.session import SessionLocal  # type: ignore[attr-defined]

        _module_supervisor_task = asyncio.create_task(run_supervisor(SessionLocal))
        logger.info("Module worker supervisor started.")


@app.on_event("shutdown")
async def stop_background_jobs() -> None:
    """Cancel background tasks gracefully on shutdown."""
    global _integrity_task, _syslog_integrity_task, _syslog_partition_task
    global _ha_beacon_task, _backup_watch_task, _module_supervisor_task
    if _module_supervisor_task and not _module_supervisor_task.done():
        _module_supervisor_task.cancel()
        try:
            await _module_supervisor_task
        except asyncio.CancelledError:
            pass
    _module_supervisor_task = None

    if _integrity_task and not _integrity_task.done():
        _integrity_task.cancel()
        try:
            await _integrity_task
        except asyncio.CancelledError:
            pass
    logger.info("Background integrity hash job stopped.")

    if _syslog_integrity_task and not _syslog_integrity_task.done():
        _syslog_integrity_task.cancel()
        try:
            await _syslog_integrity_task
        except asyncio.CancelledError:
            pass
    logger.info("Background syslog integrity hash job stopped.")

    if _ha_beacon_task and not _ha_beacon_task.done():
        _ha_beacon_task.cancel()
        try:
            await _ha_beacon_task
        except asyncio.CancelledError:
            pass
    _ha_beacon_task = None
    logger.info("Background HA beacon job stopped.")

    if _backup_watch_task and not _backup_watch_task.done():
        _backup_watch_task.cancel()
        try:
            await _backup_watch_task
        except asyncio.CancelledError:
            pass
    _backup_watch_task = None
    logger.info("Background backup notification job stopped.")

    if _syslog_partition_task and not _syslog_partition_task.done():
        _syslog_partition_task.cancel()
        try:
            await _syslog_partition_task
        except asyncio.CancelledError:
            pass
    logger.info("Background syslog partition job stopped.")


@app.get("/")
def read_root():
    return {"message": "Welcome to FreeRADIUS Manager API"}


@app.get("/health")
async def health_check():
    """Health check endpoint for container orchestration.

    Returns service status for all critical dependencies.
    """
    # version: the code this process loaded, which the deploy runner (#250)
    # compares with the release tag (the checkout is bind-mounted, so the
    # files on disk can already be the next release).
    status = {"status": "ok", "version": app.version, "services": {}}

    # Check database connectivity
    try:
        from app.db.session import SessionLocal  # type: ignore[attr-defined]

        async with SessionLocal() as db:  # type: ignore[attr-defined]
            from sqlalchemy import text

            await db.execute(text("SELECT 1"))
        status["services"]["database"] = "ok"
    except Exception:
        status["services"]["database"] = "error"
        status["status"] = "degraded"

    return status
