#!/usr/bin/env python3
"""
Simple syslog forwarder - receives UDP syslog and forwards to backend API.
"""

import socket
import json
import os
import threading
import logging
import re
import time
import itertools
import sqlite3
from collections import deque
from datetime import datetime, timezone

import requests

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

_SEVERITY_NAMES = {
    "emerg": 0, "emergency": 0, "alert": 1, "crit": 2, "critical": 2,
    "err": 3, "error": 3, "warning": 4, "warn": 4, "notice": 5,
    "info": 6, "informational": 6, "debug": 7,
}


def parse_min_severity(raw: str):
    """SYSLOG_MIN_SEVERITY: a name ("notice") or number (0-7). Empty disables."""
    value = (raw or "").strip().lower()
    if not value:
        return None
    if value.isdigit() and 0 <= int(value) <= 7:
        return int(value)
    if value in _SEVERITY_NAMES:
        return _SEVERITY_NAMES[value]
    logger.warning("Ignoring invalid SYSLOG_MIN_SEVERITY=%r", raw)
    return None


def parse_tls_verify(raw: str):
    """TLS_VERIFY: true (system CAs, default), false, or a CA certificate file."""
    value = (raw or "").strip()
    if value.lower() in ("", "true", "yes", "1"):
        return True
    if value.lower() in ("false", "no", "0"):
        return False
    return value


# Configuration
SYSLOG_HOST = os.getenv("SYSLOG_HOST", "0.0.0.0")
SYSLOG_PORT = int(os.getenv("SYSLOG_PORT", 514))
BACKEND_URL = os.getenv("BACKEND_URL", "http://backend:8000/api/syslog/ingest")
API_KEY = os.getenv("API_KEY", "syslog-secret-key")
BATCH_SIZE = int(os.getenv("BATCH_SIZE", 50))
BATCH_TIMEOUT = float(os.getenv("BATCH_TIMEOUT", 5))
# Upper bound on queued events while the backend is unreachable; oldest go first.
MAX_BUFFER = int(os.getenv("MAX_BUFFER", 50000))
# Requested UDP receive buffer; the kernel caps it at net.core.rmem_max.
SOCKET_RCVBUF = int(os.getenv("SOCKET_RCVBUF", 4 * 1024 * 1024))
SUMMARY_INTERVAL = float(os.getenv("SUMMARY_INTERVAL", 300))
SYSLOG_MIN_SEVERITY = parse_min_severity(os.getenv("SYSLOG_MIN_SEVERITY", ""))
# Disk queue file (#156); empty keeps the queue in memory.
SPOOL_PATH = os.getenv("SPOOL_PATH", "")
# Certificate check when BACKEND_URL is https (a replica posting to the primary).
TLS_VERIFY = parse_tls_verify(os.getenv("TLS_VERIFY", ""))


PROGRAM_MAX_LEN = 64  # syslog_events.program is VARCHAR(64)

_PRI_RE = re.compile(r"^<(\d{1,3})>")
# RFC 5424: VERSION TIMESTAMP HOSTNAME APP-NAME PROCID MSGID SD [MSG]
_RFC5424_RE = re.compile(r"^\d{1,2} \S+ \S+ (\S+) \S+ \S+ (.*)$", re.S)
_SD_RE = re.compile(r'^(?:-|(?:\[(?:[^\]\\]|\\.)*\])+)\s?(.*)$', re.S)
# Optional Cisco sequence number ("45: ") and origin hostname ("sw-oficina: ").
_CISCO_SEQ_RE = re.compile(r"^\d+:\s+")
_CISCO_HOST_RE = re.compile(r"^[A-Za-z0-9][\w.\-]*:\s+(?=[*.]?[A-Z][a-z]{2}\s)")
# RFC 3164 / Cisco timestamp: "Nov 23 17:52:31", "*Nov 23 2026 17:52:31.123 UTC:"
_TIMESTAMP_RE = re.compile(
    r"^[*.]?[A-Z][a-z]{2}\s+\d{1,2}\s+(?:\d{4}\s+)?\d{2}:\d{2}:\d{2}(?:\.\d+)?"
    r"(?:\s+[A-Z]{2,5})?:?\s+"
)
_TAG_RE = re.compile(r"^([^\s:\[]+)(?:\[\d+\])?:\s*(.*)$", re.S)
# MikroTik remote logging: "system,info,account user admin logged in ..."
_MIKROTIK_TOPICS_RE = re.compile(r"^([a-z]+(?:,[a-z]+)+)\s+(.*)$", re.S)
# RouterOS severity topics; the most severe one wins when several are present.
_MIKROTIK_SEVERITY = {"critical": 2, "error": 3, "warning": 4, "info": 6, "debug": 7}


def _mikrotik_without_pri(message: str):
    """RouterOS with bsd-syslog=no sends "topics message" and no <PRI>.

    Return (program, text, severity), or None when the line does not carry a
    RouterOS severity topic.
    """
    topics = _MIKROTIK_TOPICS_RE.match(message)
    if not topics:
        return None
    levels = [_MIKROTIK_SEVERITY[t] for t in topics.group(1).split(",") if t in _MIKROTIK_SEVERITY]
    if not levels:
        return None
    return topics.group(1), topics.group(2), min(levels)


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat() + "Z"


def _split_rfc3164(rest: str):
    """Return (program, message) from an RFC 3164 / vendor syslog body."""
    body = _CISCO_SEQ_RE.sub("", rest, count=1)
    body = _CISCO_HOST_RE.sub("", body, count=1)
    stamped = _TIMESTAMP_RE.match(body)
    if stamped:
        body = body[stamped.end():]
        # RFC 3164 puts HOSTNAME after the timestamp; Cisco goes straight to "%TAG:".
        first, _, remainder = body.partition(" ")
        if remainder and not first.endswith(":") and not first.startswith("%"):
            body = remainder

    tag = _TAG_RE.match(body)
    if tag:
        return tag.group(1), tag.group(2)
    topics = _MIKROTIK_TOPICS_RE.match(body)
    if topics:
        return topics.group(1), topics.group(2)
    return None, body


def parse_syslog(message: str, source_ip: str) -> dict:
    """Parse one syslog datagram.

    device_ip is always the UDP source address: the message text cannot be
    trusted to carry it (RFC 3164 headers hold a timestamp and a hostname).
    """
    facility, severity = 1, 6  # user-level / informational when PRI is missing
    program, text = None, message

    try:
        pri = _PRI_RE.match(message)
        if pri:
            priority = int(pri.group(1))
            facility, severity = priority >> 3, priority & 7
            rest = message[pri.end():]
            rfc5424 = _RFC5424_RE.match(rest)
            if rfc5424:
                app, after_header = rfc5424.groups()
                program = None if app == "-" else app
                sd = _SD_RE.match(after_header)
                text = sd.group(1) if sd else after_header
            else:
                program, text = _split_rfc3164(rest)
        else:
            mikrotik = _mikrotik_without_pri(message)
            if mikrotik:
                program, text, severity = mikrotik
    except Exception as e:
        logger.warning(f"Failed to parse syslog: {e}")
        program, text = None, message

    return {
        "device_ip": source_ip,
        "program": program[:PROGRAM_MAX_LEN] if program else None,
        "message": text.strip() or message,
        "facility": facility,
        "severity": severity,
        "received_at": _utc_now(),
    }


def post_to_backend(batch) -> bool:
    """POST one batch. Returns False on a non-2xx reply; network errors raise."""
    response = requests.post(
        BACKEND_URL,
        json=batch,
        headers={"Content-Type": "application/json", "X-API-Key": API_KEY},
        timeout=10,
        verify=TLS_VERIFY,
    )
    if response.status_code in (200, 201):
        return True
    logger.warning("Backend returned %s: %s", response.status_code, response.text[:200])
    return False


class MemoryStore:
    """Queued events in memory, oldest first; lost when the process stops."""

    def __init__(self):
        self._items = deque()  # (seq, event)
        self._seq = 0

    def __len__(self):
        return len(self._items)

    def push(self, event) -> None:
        self._seq += 1
        self._items.append((self._seq, event))

    def peek(self, limit, skip=0):
        """Up to `limit` (None = all) (seq, event) pairs after the first `skip`."""
        stop = None if limit is None else skip + limit
        return list(itertools.islice(self._items, skip, stop))

    def drop_oldest(self, count, skip=0) -> int:
        """Remove `count` events after the first `skip`; returns how many."""
        kept = [self._items.popleft() for _ in range(min(skip, len(self._items)))]
        dropped = 0
        while dropped < count and self._items:
            self._items.popleft()
            dropped += 1
        self._items.extendleft(reversed(kept))
        return dropped

    def ack(self, upto_seq) -> None:
        """Remove every event up to and including `upto_seq`."""
        while self._items and self._items[0][0] <= upto_seq:
            self._items.popleft()

    def close(self) -> None:
        pass


class SqliteStore:
    """Queued events in a SQLite file (#156): they survive restarts.

    Used on replica sites, where the primary can be unreachable for a long
    time. Rows are removed only when the backend has accepted them.
    """

    def __init__(self, path):
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS queue ("
            " seq INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT NOT NULL)"
        )
        self._count = self._db.execute("SELECT COUNT(*) FROM queue").fetchone()[0]

    def __len__(self):
        return self._count

    def push(self, event) -> None:
        self._db.execute("INSERT INTO queue (event) VALUES (?)", (json.dumps(event),))
        self._count += 1

    def peek(self, limit, skip=0):
        rows = self._db.execute(
            "SELECT seq, event FROM queue ORDER BY seq LIMIT ? OFFSET ?",
            (-1 if limit is None else limit, skip),
        ).fetchall()
        return [(seq, json.loads(event)) for seq, event in rows]

    def drop_oldest(self, count, skip=0) -> int:
        dropped = self._db.execute(
            "DELETE FROM queue WHERE seq IN"
            " (SELECT seq FROM queue ORDER BY seq LIMIT ? OFFSET ?)",
            (count, skip),
        ).rowcount
        self._count -= dropped
        return dropped

    def ack(self, upto_seq) -> None:
        self._count -= self._db.execute(
            "DELETE FROM queue WHERE seq <= ?", (upto_seq,)
        ).rowcount

    def close(self) -> None:
        self._db.close()


def make_store(spool_path=""):
    """SPOOL_PATH set: disk queue at that file; empty: memory queue."""
    if not spool_path:
        return MemoryStore()
    os.makedirs(os.path.dirname(os.path.abspath(spool_path)), exist_ok=True)
    return SqliteStore(spool_path)


class Forwarder:
    """Bounded event queue drained in batches by a sender thread.

    The UDP receive loop only calls submit(), so it never waits on the backend.
    A batch handed out by next_batch() stays in the store, "in flight", until
    deliver() confirms it; a failed batch goes back ahead of newer events.
    """

    def __init__(self, send, batch_size=50, batch_timeout=5.0, max_buffer=50000,
                 min_severity=None, store=None):
        self._send = send
        self._batch_size = max(1, batch_size)
        self._batch_timeout = batch_timeout
        self._max_buffer = max(1, max_buffer)
        self._min_severity = min_severity
        self._store = store if store is not None else MemoryStore()
        self._in_flight = deque()  # (count, last seq) per batch handed out
        self._in_flight_count = 0
        self._cond = threading.Condition()
        self._stats = dict.fromkeys(
            ("received", "filtered", "dropped", "forwarded", "failed_posts"), 0
        )
        # monotonic time the oldest queued event arrived (or the queue reloaded)
        self._oldest_at = time.monotonic() if len(self._store) else None

    def _pending_count(self) -> int:
        return len(self._store) - self._in_flight_count

    def submit(self, event) -> None:
        with self._cond:
            self._stats["received"] += 1
            if self._min_severity is not None and event.get("severity", 6) > self._min_severity:
                self._stats["filtered"] += 1
                return
            if not self._pending_count():
                self._oldest_at = time.monotonic()
            self._store.push(event)
            self._trim()
            if self._pending_count() >= self._batch_size:
                self._cond.notify()

    def _trim(self) -> None:
        excess = self._pending_count() - self._max_buffer
        if excess > 0:
            self._stats["dropped"] += self._store.drop_oldest(excess, skip=self._in_flight_count)

    def pending(self):
        with self._cond:
            return [event for _, event in self._store.peek(None, skip=self._in_flight_count)]

    def queued(self) -> int:
        """Events waiting, including a batch being sent (cheap on a disk queue)."""
        with self._cond:
            return len(self._store)

    def stats(self):
        with self._cond:
            return dict(self._stats)

    def wake(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def _ready(self) -> bool:
        pending = self._pending_count()
        if pending >= self._batch_size:
            return True
        return pending > 0 and time.monotonic() - self._oldest_at >= self._batch_timeout

    def next_batch(self, stop=None):
        """Block until a full batch is queued or the oldest event is BATCH_TIMEOUT old.

        When stop is set, return whatever is queued (possibly empty).
        """
        with self._cond:
            while not self._ready() and not (stop is not None and stop.is_set()):
                if self._pending_count():
                    remaining = self._batch_timeout - (time.monotonic() - self._oldest_at)
                    self._cond.wait(max(remaining, 0.001))
                else:
                    self._cond.wait(1.0 if stop is not None else None)
            rows = self._store.peek(self._batch_size, skip=self._in_flight_count)
            if rows:
                self._in_flight.append((len(rows), rows[-1][0]))
                self._in_flight_count += len(rows)
            # Remaining events are treated as fresh so the next partial batch
            # waits a full timeout instead of being flushed immediately.
            self._oldest_at = time.monotonic() if self._pending_count() else None
            return [event for _, event in rows]

    def deliver(self, batch) -> bool:
        """Send the oldest batch handed out; on failure it goes back to the queue."""
        if not batch:
            return True
        try:
            ok = self._send(batch)
        except Exception as e:
            logger.error("Failed to forward %d messages: %s", len(batch), e)
            ok = False
        with self._cond:
            if ok:
                count, last_seq = self._in_flight[0]
                try:
                    self._store.ack(last_seq)
                except Exception as e:
                    # Disk full or locked database: the batch stays queued and
                    # is sent again (at least once).
                    logger.error("Could not remove %d forwarded messages from the queue: %s",
                                 len(batch), e)
                    self._rewind()
                    return False
                self._in_flight.popleft()
                self._in_flight_count -= count
                self._stats["forwarded"] += len(batch)
                return True
            self._stats["failed_posts"] += 1
            self._rewind()
            self._trim()
            return False

    def _rewind(self) -> None:
        """Everything handed out goes back ahead of newer events, in order."""
        if not self._pending_count():
            self._oldest_at = time.monotonic()
        self._in_flight.clear()
        self._in_flight_count = 0

    def run(self, stop) -> None:
        """Sender loop; flushes what is left when stop is set."""
        while True:
            try:
                batch = self.next_batch(stop)
                if stop.is_set():
                    if batch:
                        self.deliver(batch)
                    return
                delivered = self.deliver(batch)
            except Exception as e:
                # A queue error must not stop forwarding for good.
                logger.error("Sender error, retrying: %s", e)
                with self._cond:
                    self._rewind()
                delivered = False
            if not delivered:
                stop.wait(self._batch_timeout)  # backend down: back off before retrying


FORWARDER = Forwarder(
    send=post_to_backend,
    batch_size=BATCH_SIZE,
    batch_timeout=BATCH_TIMEOUT,
    max_buffer=MAX_BUFFER,
    min_severity=SYSLOG_MIN_SEVERITY,
    store=make_store(SPOOL_PATH),
)


def handle_client(data, addr):
    """Parse one datagram and queue it; never blocks on the backend."""
    try:
        message = data.decode("utf-8", errors="replace").strip()
        if not message:
            return
        FORWARDER.submit(parse_syslog(message, addr[0]))
    except Exception as e:
        logger.error(f"Error handling message from {addr}: {e}")


def summary_worker(stop) -> None:
    """Log one line of counters per interval instead of one line per message."""
    previous = FORWARDER.stats()
    while not stop.wait(SUMMARY_INTERVAL):
        current = FORWARDER.stats()
        delta = {k: current[k] - previous[k] for k in current}
        logger.info(
            "Last %ds: received=%d filtered=%d forwarded=%d dropped=%d failed_posts=%d queued=%d",
            SUMMARY_INTERVAL, delta["received"], delta["filtered"], delta["forwarded"],
            delta["dropped"], delta["failed_posts"], FORWARDER.queued(),
        )
        previous = current


def open_udp_socket(host, port, rcvbuf=SOCKET_RCVBUF):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
    except OSError as e:
        logger.warning("Could not set SO_RCVBUF=%d: %s", rcvbuf, e)
    sock.bind((host, port))
    return sock


def main():
    logger.info(f"Starting syslog forwarder on {SYSLOG_HOST}:{SYSLOG_PORT}")
    logger.info(
        "Forwarding to %s (batch_size=%d, batch_timeout=%ss, max_buffer=%d, min_severity=%s)",
        BACKEND_URL, BATCH_SIZE, BATCH_TIMEOUT, MAX_BUFFER, SYSLOG_MIN_SEVERITY,
    )

    stop = threading.Event()
    threading.Thread(target=FORWARDER.run, args=(stop,), daemon=True).start()
    threading.Thread(target=summary_worker, args=(stop,), daemon=True).start()

    sock = open_udp_socket(SYSLOG_HOST, SYSLOG_PORT)
    logger.info(
        "Listening on %s:%s (SO_RCVBUF=%d)",
        SYSLOG_HOST, SYSLOG_PORT, sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF),
    )

    while True:
        try:
            data, addr = sock.recvfrom(8192)
            handle_client(data, addr)
        except Exception as e:
            logger.error(f"Error receiving data: {e}")


if __name__ == "__main__":
    main()
