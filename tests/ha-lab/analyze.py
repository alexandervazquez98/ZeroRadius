#!/usr/bin/env python3
"""Analyse the NAS simulator CSV files of the HA lab (stdlib only).

CSV line: epoch_ms,kind,id,server,result
  kind   auth | acct-start | acct-stop | syslog | mark
  result auth: ok|reject|timeout   acct: ok|timeout   syslog: sent|failed
  mark lines (written by `lab.sh mark LABEL`) carry the label in the id column.

Stored ids: lines "kind<TAB>text" (kind postauth|acct-start|acct-stop|syslog),
where text contains the id (lab<site>-<epoch>-<n>), dumped from the primary.

Usage:
  analyze.py --csv sim-b.csv sim-c.csv --stored stored.txt [--from L] [--to L] [--json]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

ID_RE = re.compile(r"lab[a-z]-\d+-\d+")
STORED_KINDS = ("postauth", "acct-start", "acct-stop", "syslog")


@dataclass(frozen=True)
class Row:
    ts_ms: int
    kind: str
    id: str
    server: str
    result: str


@dataclass(frozen=True)
class Gap:
    start_ms: int
    end_ms: int
    seconds: float
    server_before: str | None
    server_after: str | None


def parse_line(line: str) -> Row | None:
    parts = line.strip().split(",")
    if len(parts) != 5:
        return None
    try:
        ts = int(parts[0])
    except ValueError:
        return None
    return Row(ts, parts[1], parts[2], parts[3], parts[4])


def load_rows(paths: list[str]) -> dict[str, list[Row]]:
    """One list of rows per CSV file, keyed by file stem (e.g. sim-b)."""
    out: dict[str, list[Row]] = {}
    for p in paths:
        path = Path(p)
        rows = [r for r in map(parse_line, path.read_text().splitlines()) if r]
        out[path.stem] = sorted(rows, key=lambda r: r.ts_ms)
    return out


def window_bounds(
    rows: list[Row], from_label: str | None, to_label: str | None
) -> tuple[int | None, int | None]:
    marks = sorted((r.ts_ms, r.id) for r in rows if r.kind == "mark")
    start = end = None
    if from_label:
        found = [t for t, label in marks if label == from_label]
        if not found:
            raise ValueError(f"no mark {from_label!r}")
        start = found[-1]
    if to_label:
        found = [t for t, label in marks if label == to_label and (start is None or t >= start)]
        if not found:
            raise ValueError(f"no mark {to_label!r}")
        end = found[0]
    return start, end


def select(rows: list[Row], start: int | None, end: int | None) -> list[Row]:
    return [
        r
        for r in rows
        if r.kind != "mark"
        and (start is None or r.ts_ms >= start)
        and (end is None or r.ts_ms <= end)
    ]


def longest_auth_gap(rows: list[Row], start: int | None = None, end: int | None = None) -> Gap | None:
    """Longest time without a successful auth (window edges count as bounds)."""
    points: list[tuple[int, str | None]] = []
    if start is not None:
        points.append((start, None))
    points += sorted((r.ts_ms, r.server) for r in rows if r.kind == "auth" and r.result == "ok")
    if end is not None:
        points.append((end, None))
    if len(points) < 2:
        return None
    (t0, s0), (t1, s1) = max(zip(points, points[1:]), key=lambda p: p[1][0] - p[0][0])
    return Gap(t0, t1, round((t1 - t0) / 1000, 3), s0, s1)


def auth_summary(rows: list[Row], start: int | None = None, end: int | None = None) -> dict:
    auth = [r for r in rows if r.kind == "auth"]
    ids = {r.id for r in auth}
    answered = {r.id for r in auth if r.result == "ok"}
    by_server: dict[str, int] = {}
    for r in auth:
        if r.result == "ok":
            by_server[r.server] = by_server.get(r.server, 0) + 1
    gap = longest_auth_gap(rows, start, end)
    return {
        "attempts": len(auth),
        "ok": sum(r.result == "ok" for r in auth),
        "reject": sum(r.result == "reject" for r in auth),
        "timeout": sum(r.result == "timeout" for r in auth),
        "iterations": len(ids),
        "iterations_without_success": len(ids - answered),
        "ok_by_server": by_server,
        "longest_gap": asdict(gap) if gap else None,
    }


def load_stored(lines: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {k: [] for k in STORED_KINDS}
    for line in lines:
        kind, _, text = line.partition("\t")
        match = ID_RE.search(text)
        if kind in out and match:
            out[kind].append(match.group(0))
    return out


def loss_summary(rows: list[Row], stored: dict[str, list[str]]) -> dict:
    """Sent vs stored per kind. `expected` = ids the server acknowledged
    (auth ok/reject, accounting response, syslog datagram written)."""
    sent: dict[str, set[str]] = {k: set() for k in STORED_KINDS}
    expected: dict[str, set[str]] = {k: set() for k in STORED_KINDS}
    for r in rows:
        if r.kind == "auth":
            kind, ack = "postauth", r.result in ("ok", "reject")
        elif r.kind in ("acct-start", "acct-stop"):
            kind, ack = r.kind, r.result == "ok"
        elif r.kind == "syslog":
            kind, ack = "syslog", r.result == "sent"
        else:
            continue
        sent[kind].add(r.id)
        if ack:
            expected[kind].add(r.id)
    out = {}
    for kind in STORED_KINDS:
        raw = [i for i in stored.get(kind, []) if i in sent[kind]]
        uniq = set(raw)
        missing = sorted(expected[kind] - uniq)
        out[kind] = {
            "sent": len(sent[kind]),
            "expected": len(expected[kind]),
            "stored": len(uniq),
            "missing": len(missing),
            "missing_sample": missing[:5],
            "duplicates": len(raw) - len(uniq),
            "stored_unacked": len(uniq - expected[kind]),
        }
    return out


def analyse(
    files: dict[str, list[Row]],
    stored: dict[str, list[str]],
    from_label: str | None = None,
    to_label: str | None = None,
) -> dict:
    every = [r for rows in files.values() for r in rows]
    start, end = window_bounds(every, from_label, to_label)
    sel = {name: select(rows, start, end) for name, rows in files.items()}
    return {
        "window": {"from": from_label, "to": to_label, "start_ms": start, "end_ms": end},
        "sites": {name: auth_summary(rows, start, end) for name, rows in sel.items()},
        "loss": loss_summary([r for rows in sel.values() for r in rows], stored),
    }


def format_report(result: dict) -> str:
    w = result["window"]
    lines = [f"window: {w['from'] or 'start'} -> {w['to'] or 'end'}"]
    for name, s in result["sites"].items():
        lines.append(
            f"[{name}] auth attempts={s['attempts']} ok={s['ok']} reject={s['reject']} "
            f"timeout={s['timeout']} iterations_without_success={s['iterations_without_success']} "
            f"ok_by_server={s['ok_by_server']}"
        )
        g = s["longest_gap"]
        if g:
            lines.append(
                f"[{name}] longest gap without successful auth: {g['seconds']} s "
                f"(answered before by {g['server_before']}, after by {g['server_after']})"
            )
    lines.append("kind        sent expected stored missing dup stored_unacked")
    for kind, d in result["loss"].items():
        lines.append(
            f"{kind:<11} {d['sent']:>4} {d['expected']:>8} {d['stored']:>6} "
            f"{d['missing']:>7} {d['duplicates']:>3} {d['stored_unacked']:>14}"
            + (f"  e.g. {d['missing_sample']}" if d["missing"] else "")
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--csv", nargs="+", required=True)
    ap.add_argument("--stored", required=True)
    ap.add_argument("--from", dest="from_label")
    ap.add_argument("--to", dest="to_label")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        result = analyse(
            load_rows(args.csv),
            load_stored(Path(args.stored).read_text().splitlines()),
            args.from_label,
            args.to_label,
        )
    except (ValueError, OSError) as exc:
        print(f"analyze: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2) if args.json else format_report(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
