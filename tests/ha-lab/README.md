# HA failure-test lab

Builds an isolated three-node ZeroRadius lab on one Linux Docker host and runs
the failure scenarios of [docs/ha-failure-tests.md](../../docs/ha-failure-tests.md).
Nothing is published on host ports; containers and the network are prefixed
`zrhal`, files live under `$LAB` (default `~/zr-halab`).

| Node | Role | Runs |
|---|---|---|
| `a` | primary | db, backend, syslog, radius |
| `b`, `c` | replicas (sites) | db, syslog, radius |
| `zrhal-sim-b`, `zrhal-sim-c` | NAS simulators | one per site |

Each simulator acts like a NAS at its site. Every second it sends an
Access-Request for a test user to its site node, and to node `a` if the site
node does not answer within `SIM_TIMEOUT` seconds with one retry. It also sends
Accounting Start/Stop with a unique `Acct-Session-Id` and one syslog line to its
site node. Every attempt goes to `$LAB/results/sim-<site>.csv`.
`lab.sh report` compares the ids sent with the ids stored on the current
primary, so failover time and data loss are exact.

## Prerequisites

- Linux host with Docker and Compose ≥ 2.17, about 4 GB of free RAM.
- A ZeroRadius checkout at `$ZR_REPO` (default `~/zeroradius`) with a `.env`
  holding the usual secrets (`$ZR_ENV`; `.env.example` is used otherwise).
- `python3` on the host (for the report).

## Run

```bash
tests/ha-lab/lab.sh setup feat/ha-phase-2   # git ref to test
tests/ha-lab/lab.sh status
# ... scenarios below ...
tests/ha-lab/lab.sh teardown
```

Wrap every scenario in marks and report that window:

```bash
lab.sh mark s1-start
# failure and recovery steps
lab.sh mark s1-end
lab.sh report s1-start s1-end
```

## Scenarios

Run them in this order; the last one changes the primary.

| # | Scenario | Steps (after `mark`) | Watch in the report |
|---|---|---|---|
| 1 | FreeRADIUS node down | `radius-stop b`, wait 60 s, `radius-start b`, wait 60 s | site b: longest gap and `ok_by_server` (fails over to `a` and back); no accounting/postauth missing |
| 2 | Replica down, then recovery and resync | `node-stop b`, wait 120 s, `node-start b`, wait 60 s, `status` | site b fails over to `a`; replication of b back to `Status: OK`; syslog sent to the stopped node is lost (UDP) |
| 3 | Link cut between sites for one hour, queue drain | `cut c`, wait 3600 s, `restore c`, then `status` until the backlog of `zrhal-c` is 0 | site c keeps authenticating from its replica (no gap); after restore every accounting, postauth and syslog id is stored; drain time from `restore` to backlog 0 |
| 4 | Primary down plus promotion | `node-stop a`, wait 60 s, `promote b`, `repoint c`, wait 120 s | sites keep authenticating; time from `node-stop a` to `promote` finished (panel back); queued records reach the new primary; data the old primary had not replicated |
| 5 | Old primary back | `rejoin a` (sets `NODE_ROLE=replica`, recreates the containers, `join-replica.sh --reseed zrhala-db`), wait 60 s | `status`: a replicates from b; nothing written to node a |

`SIM_INTERVAL` and `SIM_TIMEOUT` (default 1 and 3 s) set the simulator cadence
and the NAS-like failover timeout; export them before `setup`.

## Notes

- The simulators are attached to the inter-site network as well, so `cut`
  disconnects them too: a cut site's NAS can reach only its local node, as in a
  real WAN outage.
- `report` reads the stored ids from the current primary (`$LAB/primary`).
- Do not use `node-start` for the old primary after a promotion: it revives the
  old containers, still `NODE_ROLE=primary` and writable.
- `teardown` removes the containers, volumes, the network and `$LAB`.
