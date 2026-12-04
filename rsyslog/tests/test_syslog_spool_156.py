"""HA #156: the forwarder's disk queue.

A replica site forwards its syslog to the primary. While the link is down the
events wait in a disk queue (SQLite file, SPOOL_PATH) that survives container
restarts, and are sent in arrival order when the primary answers again. A
batch is removed only after the backend accepted it, so a crash between
sending and confirming sends it again (at least once).

Run: python -m pytest rsyslog/tests -q   (needs `requests` installed)
"""

import importlib.util
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "syslog-forwarder.py"
_spec = importlib.util.spec_from_file_location("syslog_forwarder_spool", _PATH)
fwd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fwd)


def _ev(n):
    return {"message": f"m{n}", "severity": 6}


def _messages(events):
    return [e["message"] for e in events]


def _disk_forwarder(path, send=None, **kw):
    sent = []
    kw.setdefault("batch_size", 2)
    kw.setdefault("batch_timeout", 60)
    store = fwd.SqliteStore(str(path))
    f = fwd.Forwarder(
        send=send or (lambda batch: sent.append(list(batch)) or True), store=store, **kw
    )
    return f, sent, store


def test_queued_events_survive_a_restart(tmp_path):
    path = tmp_path / "queue.db"
    f, _, store = _disk_forwarder(path, send=lambda batch: False)
    for n in range(3):
        f.submit(_ev(n))
    assert f.deliver(f.next_batch()) is False  # primary unreachable
    store.close()

    again, sent, _ = _disk_forwarder(path, batch_timeout=0.01)  # last batch is partial
    assert _messages(again.pending()) == ["m0", "m1", "m2"]
    assert again.deliver(again.next_batch()) is True
    assert again.deliver(again.next_batch()) is True
    assert sent == [[_ev(0), _ev(1)], [_ev(2)]]
    assert again.pending() == []


def test_delivered_events_are_not_sent_again_after_a_restart(tmp_path):
    path = tmp_path / "queue.db"
    f, sent, store = _disk_forwarder(path)
    for n in range(3):
        f.submit(_ev(n))
    assert f.deliver(f.next_batch()) is True
    store.close()

    again, _, _ = _disk_forwarder(path)
    assert _messages(again.pending()) == ["m2"]


def test_batch_sent_but_not_confirmed_is_sent_again(tmp_path):
    # The process dies after next_batch() and before the backend replied.
    path = tmp_path / "queue.db"
    f, _, store = _disk_forwarder(path)
    for n in range(2):
        f.submit(_ev(n))
    assert _messages(f.next_batch()) == ["m0", "m1"]
    store.close()

    again, _, _ = _disk_forwarder(path)
    assert _messages(again.pending()) == ["m0", "m1"]


def test_failed_batch_goes_back_ahead_of_new_events(tmp_path):
    f, _, _ = _disk_forwarder(tmp_path / "queue.db", send=lambda batch: False)
    f.submit(_ev(0))
    f.submit(_ev(1))
    batch = f.next_batch()
    f.submit(_ev(2))
    assert f.deliver(batch) is False
    assert _messages(f.pending()) == ["m0", "m1", "m2"]
    assert _messages(f.next_batch()) == ["m0", "m1"]


def test_batches_follow_arrival_order_and_size(tmp_path):
    f, _, _ = _disk_forwarder(tmp_path / "queue.db")
    for n in range(5):
        f.submit(_ev(n))
    assert _messages(f.next_batch()) == ["m0", "m1"]
    assert _messages(f.next_batch()) == ["m2", "m3"]
    assert _messages(f.pending()) == ["m4"]


def test_disk_queue_is_bounded_and_drops_oldest(tmp_path):
    f, _, _ = _disk_forwarder(tmp_path / "queue.db", max_buffer=3)
    for n in range(5):
        f.submit(_ev(n))
    assert _messages(f.pending()) == ["m2", "m3", "m4"]
    assert f.stats()["dropped"] == 2


def test_bound_never_drops_the_batch_being_sent(tmp_path):
    f, sent, _ = _disk_forwarder(tmp_path / "queue.db", max_buffer=2)
    f.submit(_ev(0))
    f.submit(_ev(1))
    batch = f.next_batch()
    for n in range(2, 5):
        f.submit(_ev(n))
    assert f.deliver(batch) is True
    assert sent == [[_ev(0), _ev(1)]]
    assert _messages(f.pending()) == ["m3", "m4"]
    assert f.stats()["dropped"] == 1


@pytest.mark.parametrize("spool_path, store_type", [("", "MemoryStore"), ("queue.db", "SqliteStore")])
def test_spool_path_selects_the_disk_queue(tmp_path, spool_path, store_type):
    path = str(tmp_path / spool_path) if spool_path else ""
    assert type(fwd.make_store(path)).__name__ == store_type


def test_spool_directory_is_created(tmp_path):
    path = tmp_path / "missing" / "queue.db"
    store = fwd.make_store(str(path))
    assert path.exists()
    store.close()


def test_queued_counts_without_loading_the_queue(tmp_path):
    f, _, _ = _disk_forwarder(tmp_path / "queue.db")
    for n in range(3):
        f.submit(_ev(n))
    f.next_batch()
    assert f.queued() == 3  # the batch being sent still counts until confirmed


@pytest.mark.parametrize(
    "raw, expected",
    [("", True), ("true", True), ("YES", True), ("1", True), ("false", False), ("0", False),
     ("no", False), ("/etc/zr-certs/primary.crt", "/etc/zr-certs/primary.crt")],
)
def test_parse_tls_verify(raw, expected):
    assert fwd.parse_tls_verify(raw) == expected


def test_post_to_backend_uses_tls_setting(monkeypatch):
    seen = {}

    class Resp:
        status_code = 201
        text = ""

    def post(url, **kw):
        seen.update(kw)
        return Resp()

    monkeypatch.setattr(fwd.requests, "post", post)
    monkeypatch.setattr(fwd, "TLS_VERIFY", "/etc/zr-certs/primary.crt")
    assert fwd.post_to_backend([_ev(0)]) is True
    assert seen["verify"] == "/etc/zr-certs/primary.crt"


def test_sender_survives_a_store_error_and_keeps_draining(tmp_path):
    # Disk full or a locked database while confirming a batch must not stop
    # forwarding: the batch is sent again (at least once) and the queue drains.
    import sqlite3
    import threading
    import time

    store = fwd.SqliteStore(str(tmp_path / "queue.db"))
    sent = []
    f = fwd.Forwarder(lambda b: sent.append(list(b)) or True, batch_size=1,
                      batch_timeout=0.01, store=store)
    f.submit(_ev(1))
    f.submit(_ev(2))
    real_ack, calls = store.ack, {"n": 0}

    def flaky_ack(upto):
        calls["n"] += 1
        if calls["n"] == 1:
            raise sqlite3.OperationalError("database or disk is full")
        return real_ack(upto)

    store.ack = flaky_ack
    stop, errors = threading.Event(), []
    previous_hook = threading.excepthook
    threading.excepthook = lambda args: errors.append(args.exc_value)
    try:
        worker = threading.Thread(target=f.run, args=(stop,))
        worker.start()
        deadline = time.monotonic() + 3
        while f.queued() and time.monotonic() < deadline:
            time.sleep(0.02)
        stop.set()
        f.wake()
        worker.join(2)
    finally:
        threading.excepthook = previous_hook

    assert errors == []
    assert f.queued() == 0
    assert _messages(sum(sent, [])) == ["m1", "m1", "m2"]  # m1 resent after the failed confirm


def test_trim_while_in_flight_then_failure_keeps_order(tmp_path):
    f, _, _ = _disk_forwarder(tmp_path / "queue.db", send=lambda batch: False,
                              batch_size=3, max_buffer=5)
    for n in range(3):
        f.submit(_ev(n))
    batch = f.next_batch()
    for n in range(3, 12):
        f.submit(_ev(n))
    assert f.deliver(batch) is False
    numbers = [int(m[1:]) for m in _messages(f.pending())]
    assert numbers == sorted(numbers)
    assert numbers[-1] == 11 and len(numbers) == 5
