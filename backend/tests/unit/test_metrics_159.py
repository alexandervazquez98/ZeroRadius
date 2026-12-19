"""Unit tests: GET /metrics, Prometheus text for nodes and backups (#159)."""

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db.session import get_db
from app.routers import metrics
from app.services.backup_status import get_backup_status
from app.services.node_status import build_nodes

NOW = datetime(2026, 12, 5, 12, 0, 0, tzinfo=timezone.utc)
NAIVE_NOW = NOW.replace(tzinfo=None)


def row(name="radius-a", role="primary", age=10, lag=None, backlog=0, ss="ok"):
    sent = NAIVE_NOW - timedelta(seconds=age)
    return SimpleNamespace(
        node_name=name, node_role=role, sent_at=sent, received_at=sent,
        first_seen_at=NAIVE_NOW - timedelta(days=3),
        replication_lag_seconds=lag, queue_backlog=backlog, status_server=ss,
        app_version=None,
    )


def write_state(d: Path, kind: str, ok=True, last_success="2026-12-05T02:30:40Z"):
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{kind}.json").write_text(json.dumps({
        "kind": kind, "ok": ok, "last_attempt": last_success,
        "last_success": last_success, "file": None, "error": None,
    }))


def render(rows, state: Path) -> str:
    return metrics.render_metrics(
        build_nodes(rows, NOW), get_backup_status(state_dir=state, now=NOW), NOW
    )


def samples(text: str, name: str) -> list[str]:
    return [l for l in text.splitlines() if l.startswith(name + "{") or l.startswith(name + " ")]


@pytest.fixture
def state(tmp_path):
    d = tmp_path / "state"
    write_state(d, "full")
    write_state(d, "binlogs", last_success="2026-12-05T11:55:00Z")
    return d


def test_node_series_names_labels_and_values(state):
    text = render(
        [row("radius-a", "primary", age=30, backlog=4),
         row("radius-b", "replica", age=95, lag=7, backlog=120, ss="failed")],
        state,
    )
    assert samples(text, "zr_node_heartbeat_age_seconds") == [
        'zr_node_heartbeat_age_seconds{node="radius-a",role="primary"} 30',
        'zr_node_heartbeat_age_seconds{node="radius-b",role="replica"} 95',
    ]
    assert samples(text, "zr_node_replication_lag_seconds") == [
        'zr_node_replication_lag_seconds{node="radius-b"} 7'
    ]
    assert samples(text, "zr_node_queue_backlog") == [
        'zr_node_queue_backlog{node="radius-a"} 4',
        'zr_node_queue_backlog{node="radius-b"} 120',
    ]
    assert samples(text, "zr_node_status_server_up") == [
        'zr_node_status_server_up{node="radius-a"} 1',
        'zr_node_status_server_up{node="radius-b"} 0',
    ]


def test_null_and_disabled_values_have_no_series(state):
    text = render([row(lag=None, ss="disabled")], state)
    assert samples(text, "zr_node_replication_lag_seconds") == []
    assert samples(text, "zr_node_status_server_up") == []
    # the families are still declared
    assert "# TYPE zr_node_replication_lag_seconds gauge" in text


def test_backup_series(state):
    text = render([], state)
    full_ts = int(datetime(2026, 12, 5, 2, 30, 40, tzinfo=timezone.utc).timestamp())
    bin_ts = int(datetime(2026, 12, 5, 11, 55, tzinfo=timezone.utc).timestamp())
    assert samples(text, "zr_backup_last_success_timestamp_seconds") == [
        f'zr_backup_last_success_timestamp_seconds{{kind="full"}} {full_ts}',
        f'zr_backup_last_success_timestamp_seconds{{kind="binlogs"}} {bin_ts}',
    ]
    assert samples(text, "zr_backup_last_run_ok") == [
        'zr_backup_last_run_ok{kind="full"} 1',
        'zr_backup_last_run_ok{kind="binlogs"} 1',
    ]
    assert samples(text, "zr_backup_recorded") == ["zr_backup_recorded 1"]


def test_failed_run_reports_zero_but_keeps_last_success(tmp_path):
    d = tmp_path / "s"
    write_state(d, "full", ok=False)
    text = render([], d)
    assert 'zr_backup_last_run_ok{kind="full"} 0' in text
    assert 'zr_backup_last_success_timestamp_seconds{kind="full"}' in text
    assert samples(text, "zr_backup_recorded") == ["zr_backup_recorded 1"]


def test_never_run_has_no_backup_series(tmp_path):
    text = render([], tmp_path / "empty")
    assert samples(text, "zr_backup_last_success_timestamp_seconds") == []
    assert samples(text, "zr_backup_last_run_ok") == []
    assert samples(text, "zr_backup_recorded") == ["zr_backup_recorded 0"]


def test_binlogs_never_run_is_absent_but_full_present(tmp_path):
    d = tmp_path / "s"
    write_state(d, "full")
    text = render([], d)
    assert samples(text, "zr_backup_last_run_ok") == ['zr_backup_last_run_ok{kind="full"} 1']


def test_label_values_are_escaped(state):
    text = render([row('we"ird\\na\nme')], state)
    assert 'node="we\\"ird\\\\na\\nme"' in text
    assert all(re.match(r"^(#|zr_)", l) for l in text.splitlines())


def test_text_ends_with_newline_and_declares_every_family(state):
    text = render([row()], state)
    assert text.endswith("\n")
    for name in (
        "zr_node_heartbeat_age_seconds", "zr_node_replication_lag_seconds",
        "zr_node_queue_backlog", "zr_node_status_server_up",
        "zr_backup_last_success_timestamp_seconds", "zr_backup_last_run_ok",
        "zr_backup_recorded",
    ):
        assert f"# TYPE {name} gauge" in text


class FakeDb:
    def __init__(self, rows):
        self.rows = rows
        self.queries = 0

    async def execute(self, _query):
        self.queries += 1
        rows = self.rows
        return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: rows))


@pytest.fixture
def client(monkeypatch, state):
    monkeypatch.setenv("BACKUP_STATE_DIR", str(state))
    app = FastAPI()
    app.include_router(metrics.router)
    db = FakeDb([row("radius-a", age=0)])
    app.dependency_overrides[get_db] = lambda: db
    c = TestClient(app)
    c.db = db
    return c


def test_disabled_without_token_is_404(client, monkeypatch):
    monkeypatch.delenv("METRICS_TOKEN", raising=False)
    assert client.get("/metrics", headers={"Authorization": "Bearer x"}).status_code == 404
    monkeypatch.setenv("METRICS_TOKEN", "")
    assert client.get("/metrics").status_code == 404
    assert client.db.queries == 0


@pytest.mark.parametrize(
    "header", [None, "", "Bearer", "Bearer wrong", "Basic s3cret", "s3cret"]
)
def test_wrong_or_missing_token_is_401(client, monkeypatch, header):
    monkeypatch.setenv("METRICS_TOKEN", "s3cret")
    headers = {} if header is None else {"Authorization": header}
    response = client.get("/metrics", headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert client.db.queries == 0


def test_valid_token_returns_text_exposition(client, monkeypatch):
    monkeypatch.setenv("METRICS_TOKEN", "s3cret")
    response = client.get("/metrics", headers={"Authorization": "Bearer s3cret"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain; version=0.0.4")
    assert 'zr_node_queue_backlog{node="radius-a"} 0' in response.text
    assert "zr_backup_recorded 1" in response.text


def test_repeated_scrapes_are_never_rate_limited(client, monkeypatch):
    monkeypatch.setenv("METRICS_TOKEN", "s3cret")
    headers = {"Authorization": "Bearer s3cret"}
    assert all(client.get("/metrics", headers=headers).status_code == 200 for _ in range(150))
