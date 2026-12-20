"""
Integration tests: root / and /system/ntp-status endpoints.

Verifies:
- GET / is public and returns 200 with a welcome message
- GET /system/ntp-status requires admin or superadmin
- helpdesk cannot access ntp-status (403)
"""

from datetime import datetime, timezone

import pytest


class TestRootEndpoint:
    """GET / — public health check."""

    async def test_root_returns_200(self, async_client):
        resp = await async_client.get("/")
        assert resp.status_code == 200
        assert "message" in resp.json()


class TestHealthVersion:
    """GET /health reports the version of the running code (#250)."""

    async def test_health_reports_the_app_version(self, async_client):
        from app.main import app

        resp = await async_client.get("/health")
        assert resp.status_code == 200
        assert resp.json()["version"] == app.version


class TestSystemNTPStatus:
    """GET /system/ntp-status — admin/superadmin only."""

    async def test_superadmin_can_read_ntp_status(self, async_client, superadmin_token):
        resp = await async_client.get(
            "/system/ntp-status",
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        # 200 if ntpd/chrony is available; service may return 200 even without
        # an actual NTP daemon (ntp_status service handles gracefully)
        assert resp.status_code == 200

    async def test_admin_can_read_ntp_status(self, async_client, admin_token):
        resp = await async_client.get(
            "/system/ntp-status",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code == 200

    async def test_ntp_status_reports_not_configured_without_server(
        self, async_client, admin_token, monkeypatch
    ):
        from app.services import ntp_status

        monkeypatch.delenv("NTP_SERVER", raising=False)
        ntp_status.clear_cache()
        resp = await async_client.get(
            "/system/ntp-status",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        ntp_status.clear_cache()
        assert resp.status_code == 200
        body = resp.json()
        assert body["configured"] is False
        assert body["alert"] is False

    async def test_helpdesk_cannot_read_ntp_status(self, async_client, helpdesk_token):
        resp = await async_client.get(
            "/system/ntp-status",
            headers={"Authorization": f"Bearer {helpdesk_token}"},
        )
        assert resp.status_code == 403

    async def test_readonly_cannot_read_ntp_status(self, async_client, readonly_token):
        resp = await async_client.get(
            "/system/ntp-status",
            headers={"Authorization": f"Bearer {readonly_token}"},
        )
        assert resp.status_code == 403

    async def test_unauthenticated_cannot_read_ntp_status(self, async_client):
        resp = await async_client.get("/system/ntp-status")
        assert resp.status_code in (401, 403)


class TestSystemBackupStatus:
    """GET /system/backup-status — admin/superadmin only (#157)."""

    async def test_admin_reads_the_backup_status(self, async_client, admin_token, tmp_path, monkeypatch):
        state = tmp_path / "state"
        state.mkdir()
        (state / "full.json").write_text(
            '{"kind": "full", "ok": false, "last_attempt": "2026-12-05T02:30:00Z", '
            '"last_success": null, "file": null, "error": "disk full"}'
        )
        monkeypatch.setenv("BACKUP_STATE_DIR", str(state))

        resp = await async_client.get(
            "/system/backup-status", headers={"Authorization": f"Bearer {admin_token}"}
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["alert"] is True
        assert "last full backup failed: disk full" in body["reasons"]
        assert body["full"]["ok"] is False
        assert body["binlogs"] is None

    async def test_backup_status_returns_the_full_run_details(self, async_client, admin_token, tmp_path, monkeypatch):
        state = tmp_path / "state"
        state.mkdir()
        (state / "full.json").write_text(
            '{"kind": "full", "ok": true, "last_attempt": "2026-12-05T02:30:40Z", '
            '"last_success": "2026-12-05T02:30:40Z", "file": "20261205T023000Z.mbstream.gz", '
            '"error": null, "started_at": "2026-12-05T02:30:00Z", '
            '"finished_at": "2026-12-05T02:30:40Z", "duration_seconds": 40, "size_bytes": 2048}'
        )
        monkeypatch.setenv("BACKUP_STATE_DIR", str(state))

        resp = await async_client.get(
            "/system/backup-status", headers={"Authorization": f"Bearer {admin_token}"}
        )

        assert resp.status_code == 200
        full = resp.json()["full"]
        assert full["started_at"] == "2026-12-05T02:30:00Z"
        assert full["finished_at"] == "2026-12-05T02:30:40Z"
        assert full["duration_seconds"] == 40
        assert full["size_bytes"] == 2048
        assert full["file"] == "20261205T023000Z.mbstream.gz"

    async def test_backup_status_reports_a_running_full_backup(self, async_client, admin_token, tmp_path, monkeypatch):
        state = tmp_path / "state"
        state.mkdir()
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        (state / "full.progress.json").write_text(
            '{"started_at": "2026-12-05T02:30:00Z", "updated_at": "%s", "bytes_done": 400, '
            '"bytes_total": 1000, "percent": 40, "eta_seconds": 240}' % now
        )
        monkeypatch.setenv("BACKUP_STATE_DIR", str(state))

        resp = await async_client.get(
            "/system/backup-status", headers={"Authorization": f"Bearer {admin_token}"}
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["running"] == {"started_at": "2026-12-05T02:30:00Z", "percent": 40, "eta_seconds": 240}
        assert body["reasons"] == ["no backup recorded"]

    async def test_backup_status_running_is_null_when_idle(self, async_client, admin_token, tmp_path, monkeypatch):
        monkeypatch.setenv("BACKUP_STATE_DIR", str(tmp_path))

        resp = await async_client.get(
            "/system/backup-status", headers={"Authorization": f"Bearer {admin_token}"}
        )

        assert resp.status_code == 200
        assert resp.json()["running"] is None

    async def test_backup_status_returns_the_next_scheduled_full(self, async_client, admin_token, tmp_path, monkeypatch):
        monkeypatch.setenv("BACKUP_STATE_DIR", str(tmp_path))
        monkeypatch.setenv("BACKUP_TIME", "02:30")

        resp = await async_client.get(
            "/system/backup-status", headers={"Authorization": f"Bearer {admin_token}"}
        )

        assert resp.status_code == 200
        next_full = datetime.fromisoformat(resp.json()["next_full_at"].replace("Z", "+00:00"))
        assert (next_full.hour, next_full.minute) == (2, 30)
        assert 0 < (next_full - datetime.now(timezone.utc)).total_seconds() <= 86400

    async def test_helpdesk_cannot_read_the_backup_status(self, async_client, helpdesk_token):
        resp = await async_client.get(
            "/system/backup-status", headers={"Authorization": f"Bearer {helpdesk_token}"}
        )
        assert resp.status_code == 403


# ---------------------------------------------------------------------------
# System health endpoints (#121, #128)
# ---------------------------------------------------------------------------
import asyncio
import time
from unittest.mock import patch

from app.services.ntp_status import NTPStatus
from app.services.system_health import ContainerStats, SystemResources


def _container(name: str) -> ContainerStats:
    return ContainerStats(
        id="abc123def456", name=name, status="running", state="running",
        cpu_percent=1.5, memory_usage_mb=80.0, memory_limit_mb=2000.0,
        memory_percent=4.0, network_rx_mb=1.0, network_tx_mb=2.0,
    )


_RESOURCES = SystemResources(
    cpu_percent=10.0, cpu_count=2, memory_total_gb=2.0, memory_used_gb=1.0,
    memory_percent=50.0, disk_total_gb=100.0, disk_used_gb=10.0,
    disk_percent=10.0, network_interfaces=["eth0"],
)


_NTP = NTPStatus(
    synchronized=True, offset_ms=1.0, stratum=2, reference_server="10.0.0.1",
    last_sync=None, alert=False,
)


class TestSystemHealthContainers:
    async def test_regression_containers_endpoint_returns_200_121(self, async_client, admin_token):
        with patch("app.routers.system.get_container_stats",
                   return_value=[_container("radius-backend"), _container("radius-db")]):
            resp = await async_client.get(
                "/system/health/containers",
                headers={"Authorization": f"Bearer {admin_token}"},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 2
        assert body["running"] == 2
        assert [c["name"] for c in body["containers"]] == ["radius-backend", "radius-db"]


class TestSystemHealthDoesNotBlockEventLoop:
    """A slow health call must not delay other requests (#128)."""

    @pytest.mark.parametrize("path,target,value", [
        ("/system/health/containers", "app.routers.system.get_container_stats", []),
        ("/system/health/resources", "app.routers.system.get_system_resources", _RESOURCES),
        ("/system/ntp-status", "app.routers.system.get_ntp_status", _NTP),
    ])
    async def test_regression_slow_health_call_does_not_block_other_requests_128(
        self, async_client, admin_token, path, target, value
    ):
        def slow(*_args, **_kwargs):
            time.sleep(1.0)
            return value

        with patch(target, side_effect=slow):
            started = time.perf_counter()
            slow_request = asyncio.create_task(async_client.get(
                path, headers={"Authorization": f"Bearer {admin_token}"},
            ))
            await asyncio.sleep(0.1)  # let the slow request start
            fast = await async_client.get("/")
            fast_done = time.perf_counter() - started
            slow_resp = await slow_request

        assert fast.status_code == 200
        assert slow_resp.status_code == 200
        # Blocking the event loop would push this past the 1 s slow call.
        assert fast_done < 0.6, f"GET / finished {fast_done:.2f}s after {path} started"
