# HA failure tests: plan and results

Each failure scenario of the HA design, tested on a lab before production,
with its procedure, the expected result and what was observed, measured
against the agreed recovery targets. Re-run the lab with
[tests/ha-lab](../tests/ha-lab/README.md) after any change to replication,
the write queue, the heartbeat or the scripts.

## Targets

| Target | Value |
|---|---|
| Authentication at a site, link cut or primary loss | no interruption (the site authenticates from its local replica) |
| FreeRADIUS node down | NAS fails over within its RADIUS timeout, ≤ 30 s |
| Primary loss: panel and configuration writes back | ≤ 15 min after a manual promotion |
| RPO accounting, access log, syslog | 0 (queued) |
| RPO configuration changes | ≤ replication lag (seconds) |
| RPO database restore | ≤ `BACKUP_BINLOG_INTERVAL` (5 min) |

## Lab

Three nodes on one Docker host, isolated networks: `a` primary (db, backend,
syslog, radius), `b` and `c` replica sites (db, syslog, radius). One NAS
simulator per site sends an Access-Request every second to its site node,
falling back to node `a` after a 3 s timeout with one retry (like a NAS with a
second RADIUS server), plus Accounting Start/Stop with a unique session id and
one syslog line. Loss is counted exactly: every id the simulator sent and the
server acknowledged must be stored on the primary. Baseline: one successful
authentication about every 2 s per site (1 s interval plus the request), so a
longest gap of about 2 s means no interruption.

Version tested: tracker `feat/ha-phase-2` at 2824fdd (#154–#159), on
2026-12-06.

## Results

| # | Scenario | Target | Observed | Verdict |
|---|---|---|---|---|
| 1 | FreeRADIUS node down | NAS failover ≤ 30 s, RPO 0 | failover on every request, longest gap 2.1 s; 0 lost | Pass |
| 2 | Replica node down, recovery and resync | NAS failover ≤ 30 s, RPO 0 | longest gap 2.1 s; accounting and access log 0 lost; replica resynced, lag 0 s; **syslog sent to the stopped node lost (59 lines in 2 min)** | Pass, with a gap (syslog) |
| 3 | Link cut between sites for one hour, queue drain | no interruption, RPO 0 | longest gap 2.05 s at the cut site, all answered locally; 0 lost; syslog queue drained in < 40 s, RADIUS queue within 2.5 min | Pass |
| 4 | Primary down plus promotion | no interruption at sites, panel back ≤ 15 min, RPO 0 | site c no gap; **site b (promoted node) 21 s without authentication while `promote` restarted its services**; panel back 110 s after the failure (promote itself 39 s); accounting and access log 0 lost; **14 syslog lines lost during the restart** | Pass, with gaps (promotion restart; fixed by #180, re-run passes) |
| 5 | Old primary back as a replica | rejoins without data mixing | rejoined, lag 0 s; sites unaffected, 0 lost; no data mixed; **restarted with its old containers, node a ran writable as `primary` for 100 s before the rejoin** | Pass, with a gap (old primary boots writable; fenced by #179, re-run passes) |

### 1. FreeRADIUS node down

- **Procedure:** `lab.sh mark s1-start`; `lab.sh radius-stop b`; wait 60 s;
  `lab.sh radius-start b`; wait 60 s; `lab.sh mark s1-end`; `lab.sh report s1-start s1-end`.
- **Expected:** site b's NAS fails over to node a within its timeout and back
  to node b when it returns; nothing lost.
- **Observed:** 94 requests from site b: 64 answered, 34 by node b and 30 by
  node a after node b refused. Every iteration was answered, and the longest
  gap was 2.06 s, the same as the baseline. Site c was not affected (64/64 by
  node c). Stored on the primary, sent and acknowledged: access log 128/128,
  Accounting Start 128/128, Stop 128/128, syslog 128/128.
- **Note:** a stopped container refuses packets at once, so the failover was
  immediate. A server that hangs instead would make the NAS wait its timeout
  (3 s and one retry here, still within the target).

### 2. Replica node down, recovery and resync

- **Procedure:** `mark s2-start`; `node-stop b` (db, radius, syslog); wait
  120 s; `node-start b`; wait 60 s; `mark s2-end`; `report s2-start s2-end`.
- **Expected:** site b fails over to node a; on restart node b catches up by
  replication and serves again; nothing lost.
- **Observed:** 103 of 103 iterations answered (69 by node a while node b was
  down), longest gap 2.07 s. Access log 207/207 and accounting 207/207 and
  208/208 stored. After the restart node b replicated again with lag 0 s and
  answered again. Syslog: 208 lines sent, 59 of them while node b was stopped;
  the 149 that reached a running node were all stored, the 59 were lost.
- **Gap:** the NAS sends syslog over UDP to its site node only. The disk queue
  protects syslog while the site node runs and the link is down, not while the
  site node itself is down.

### 3. Link cut between sites for one hour, queue drain

- **Procedure:** `mark s3-start`; `cut c`; wait 3600 s; `restore c`; `status`
  until the backlog of `zrhal-c` is 0; `mark s3-end`; `report s3-start s3-end`.
- **Expected:** site c keeps authenticating from its local replica with no
  gap; its accounting, access log and syslog queue on node c and reach the
  primary after the restore; nothing lost.
- **Observed:** the link was down from about 18:05:36 to 19:05:40 UTC (first
  and last failed forward to the primary in node c's logs). Site c: 1844 of
  1844 requests answered, all by node c, longest gap 2.05 s, the same as the
  baseline. Site b was not affected (1845/1845 by node b). Stored on the
  primary, sent and acknowledged: access log 3689/3689, Accounting Start
  3688/3688, Stop 3689/3689, syslog 3689/3689, no duplicates. Both replicas
  back at lag 0 s.
- **Drain:** node c's syslog spool held about 1785 lines and was empty by the
  next 5-minute stats line, under 40 s after the restore. The RADIUS detail
  queues (accounting and access log) reached backlog 0 before `s3-end`, at
  most 2.5 min after the restore; the exact drain time was not captured,
  because the heartbeat keeps only the latest backlog and records store the
  event time, not the insert time.

### 4. Primary down plus promotion

- **Procedure:** `mark s4-start`; `node-stop a`; wait 60 s; `promote b`;
  `repoint c`; wait 120 s; `mark s4-end`; `report s4-start s4-end`.
- **Expected:** both sites keep authenticating from their local nodes; node b
  becomes the primary and serves the panel; node c follows it; queued
  records reach the new primary.
- **Observed:** node a stopped at 22:08:46; `promote b` ran from 22:09:57 to
  22:10:36 (39 s) and `repoint c` took under 1 s. Panel and configuration
  writes were back 110 s after the failure, 60 s of them the deliberate wait.
  Site c: 113 of 113 requests answered by node c, longest gap 2.06 s. Site b:
  answered by node b before and after, but from 22:10:09 to 22:10:30 node b's
  RADIUS was restarting as part of the promotion and node a, its fallback, was
  down, so 20 iterations went unanswered and the longest gap was 23.2 s.
  Stored on the new primary, among the records acknowledged: access log
  216/216, accounting 215/215 and 215/215, syslog 221/221, no duplicates.
  The 20 unanswered accounting requests were never acknowledged, so a real
  NAS keeps and retransmits them. Of 235 syslog lines, 14 were sent to node
  b's syslog while it restarted and were lost. Node c replicates from node b
  with lag 0 s.
- **Gaps:** the promotion restarts the promoted node's RADIUS and syslog. A
  site whose fallback server is the failed primary has no server for about
  20 s, within a 30 s NAS timeout budget but not zero. Syslog over UDP is
  lost during that restart, the same class of gap as scenario 2.
- **Re-run with the fix (#180):** node a stopped, `promote b` now runs
  `up -d --no-recreate`: node b's database, FreeRADIUS and syslog kept
  running and only its panel backend started. Site b: longest gap 2.06 s
  during the promotion, the same as the baseline; nothing lost. Restarting
  node b's database afterwards brought it back writable (promotion marker),
  with about 25 s without authentication while FreeRADIUS reconnected, as for
  any database restart. Recreating node b with the primary role removed the
  marker.

### 5. Old primary back as a replica

- **Procedure (as run):** `mark s5-start`; set `NODE_ROLE=replica` in
  `$LAB/a/.env`; `node-start a`; `join-replica.sh --reseed`; wait 60 s;
  `mark s5-final`; `report s5-start s5-final`. The lab now does the role
  change, recreate and reseed in one step: `lab.sh rejoin a`.
- **Expected:** node a rejoins as a replica of node b, discarding what it had
  not replicated, and nothing written while it was away is mixed in.
- **Observed:** `node-start` revived node a's old containers, which still had
  `NODE_ROLE=primary`: from 22:13:23 to 22:15:04 node a was writable, ran its
  panel backend, and its heartbeat reported it as `primary` to node b, so
  `node_heartbeats` showed two primaries. `join-replica.sh` refused to run on
  a primary, as designed. After recreating the containers with the replica
  role, the reseed took 1 s and node a replicated from node b with lag 0 s.
  No simulator traffic reached node a while it was writable, and the reseed
  replaced its database, so nothing was mixed. Sites b and c: 98 of 98
  answered locally, longest gap 2.06 s; access log, accounting and syslog
  196/196 stored.
- **Gap:** the services use `restart: unless-stopped`, so an old primary
  whose host comes back on its own (power, reboot) starts as a writable
  primary before anyone changes its role. A NAS that still lists it as a
  server would then write accounting there, and those records would be lost
  at the reseed. The procedure must keep the old primary from starting, or
  the stack must refuse to start as primary while another primary exists.
- **Re-run with the fix (#179):** with `HA_PRIMARY_NAME` set on every node,
  node b (then the primary) was stopped, node a promoted and node b started
  again with its old containers and its network. Its database logged
  `another primary (server_id …) answers at db-primary and accepts writes`
  and started with `read_only = 1`; its heartbeat and the 51 accounting and
  access log records its site sent it meanwhile stayed in its queue. After
  `lab.sh rejoin b` they all reached node a: access log 463/463, accounting
  462/462 and 463/463, syslog 397/397.
