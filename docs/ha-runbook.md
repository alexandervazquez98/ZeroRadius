# HA runbook: add a replica, fail over, bring the old primary back

ZeroRadius changes its database topology from the command line, on each node,
with three scripts in `scripts/ha/`. The admin panel cannot do it: it runs on
the primary, which is exactly what is missing during a failover. To build the
system from scratch, start with the [HA guide](ha-guide.md). Read §6.7 of
[deployment.md](deployment.md) first for what a primary and a replica run.

| Script | Run on | Does |
|---|---|---|
| `join-replica.sh [--reseed]` | the new replica | copies the database from the primary and starts GTID replication |
| `promote.sh [--force]` | the replica that becomes primary | stops replication, makes it writable, sets `NODE_ROLE=primary` in `.env` |
| `repoint.sh [--host NAME] [--port N]` | every other replica | follows the new primary by GTID, without copying the data again |
| `replication-status.sh` | any node | role, replication threads, lag, GTID position |

All of them run from the ZeroRadius directory of the node, read their settings
from that node's `.env`, accept the database container name as last argument
(default `radius-db`), and exit `0` on success, `1` when they refuse or fail,
`2` when MariaDB cannot be reached. They are safe to run again: a second run
reports the current state and changes nothing.

## Before you start

| Setting | Primary | Replica |
|---|---|---|
| `NODE_ROLE` | `primary` | `replica` |
| `NODE_NAME` | unique per node | unique per node |
| `DB_PRIMARY_HOST` | — | stable name of the primary (DNS) |
| `HA_PRIMARY_NAME` | stable name of the primary (DNS) | same value |
| `SYSLOG_FORWARD_URL` | — | primary's syslog ingest, by its stable panel name |
| `DB_REPLICATION_PASSWORD` | same on every node | same on every node |
| `MYSQL_ROOT_PASSWORD`, `MYSQL_*` | same on every node | same on every node |
| `DB_BIND_ADDRESS` | address replicas connect to | — |
| `DB_LOCAL_HOST` | same value as `DB_BIND_ADDRESS` | — |

- **Stable primary name.** Replicas reach the primary through
  `DB_PRIMARY_HOST`, a DNS record you control (short TTL, e.g. 60 s). A
  failover then moves that one record instead of editing every replica. Use
  DNS, not `/etc/hosts` on the host: the database container does not read the
  host's `/etc/hosts`.
- **`HA_PRIMARY_NAME` on every node.** The same stable name. A node that starts
  with `NODE_ROLE=primary` asks it which server answers; if another server
  answers and accepts writes, the node was demoted while it was down and its
  database starts read-only (see "Bring the old primary back").
- **`DB_LOCAL_HOST` on the primary.** With the Linux override, FreeRADIUS reads
  the local database on `127.0.0.1`, but once `DB_BIND_ADDRESS` is set MariaDB
  is published only on that address. Set `DB_LOCAL_HOST` to the same address,
  or FreeRADIUS on the primary loses its database. A primary started with plain
  `docker compose` (no Linux override) publishes MariaDB through a
  `docker-compose.override.yml` instead and leaves `DB_LOCAL_HOST` unset
  (§6.7 of deployment.md).
- **Firewall.** Allow TCP 3306 on the primary only from the replica nodes, in
  Docker's `DOCKER-USER` chain: ufw does not filter published ports (§7 of
  deployment.md). The scripts connect to the primary as `root` to create
  the replication user and copy the data.

## Add a replica site

1. Install ZeroRadius on the new node and write its `.env` with
   `NODE_ROLE=replica` and the settings above.
2. Start it: `./scripts/start.sh up -d` (runs only `db`, `radius` and `syslog`).
3. Join it:

   ```bash
   ./scripts/ha/join-replica.sh
   # Replica joined: replicating from db-primary.example.net (GTID start 0-11-42).
   ```

4. Check it: `./scripts/ha/replication-status.sh` shows `Status: OK` and the lag.

The copy is one consistent snapshot taken with `mariadb-dump`; a large
`syslog_events` table makes it take longer. Running `join-replica.sh` on a
replica that already replicates from `DB_PRIMARY_HOST` changes nothing. To
discard a replica's data and copy it again (for example after it diverged),
run `join-replica.sh --reseed`.

## Fail over to a replica

Replication is asynchronous: changes the primary committed but had not sent
yet are lost with it (the RPO is the replication lag that
`replication-status.sh` shows, normally 0 s).
RADIUS accounting and the authentication log written on replica sites while
the primary is down are not lost: they wait in each node's queue (§6.3) and
are written to whichever node `DB_PRIMARY_HOST` points to once it is back.

1. **Make sure the old primary stays down.** Stop it (`docker compose stop`
   on that node) or cut it off. Two writable primaries diverge, and
   `promote.sh` refuses while the old one still accepts writes.
2. **Pick the replica to promote**: the one with the highest `GTID position`
   in `replication-status.sh`; it has received the most changes.
3. **Promote it**, on that replica:

   ```bash
   ./scripts/ha/promote.sh
   ./scripts/backup/restore-files.sh --apply   # keys and files of the old primary; asks for the recovery key
   ./scripts/start.sh up -d --no-recreate   # adds the panel, backend and backups
   ```

   Skip `restore-files.sh` if no recovery key was ever created
   ([backup-runbook.md](backup-runbook.md#server-files)); then set `ZR_VAULT_KEY`
   by hand.

   `promote.sh` first applies everything the replica received, then stops
   replication, makes the database writable, creates the replication user and
   sets `NODE_ROLE=primary` in `.env` (backup in `.env.bak-<time>`; it also
   comments out `DB_PRIMARY_HOST`, so this node writes locally after the
   recreate below). `--no-recreate` leaves FreeRADIUS, syslog and the database
   running, so the site keeps authenticating: its NAS's other server is the
   failed primary. They keep working with the new role: the database is
   already writable (a marker in its volume keeps it writable if it restarts),
   FreeRADIUS writes through the stable name, which you move next, and syslog
   forwards to the panel name. Until they are recreated the Nodes page lists
   this node as `replica`.
4. **Move the stable names**: point the `DB_PRIMARY_HOST` DNS record (and the
   panel name in `SYSLOG_FORWARD_URL`, if it is a different record) to the new
   primary. Syslog that replica sites queued meanwhile then reaches it.
5. **Repoint every other replica**, on each of them:

   ```bash
   ./scripts/ha/repoint.sh
   ```

   It continues replication from what the replica already applied. If it
   reports that the replica has changes the new primary lacks (error 1236), the
   replica was ahead of the promoted node: run `join-replica.sh --reseed` there.
6. Point the NAS and operators at the new primary's panel and RADIUS address
   if they used the old one directly.
7. **Recreate the new primary's containers** once its site's NAS have another
   RADIUS server again (the old primary rejoined, or another replica added):
   set `DB_BIND_ADDRESS` and `DB_LOCAL_HOST` as for any primary, then
   `./scripts/start.sh up -d`. FreeRADIUS is down for up to a minute while the
   database restarts.

A planned switchover (moving the primary on purpose) follows the same steps:
stop the old primary first, then promote.

## Bring the old primary back

The old primary may hold changes that never reached the others. Its
containers still say `NODE_ROLE=primary`, and they restart on their own when
its host comes back. With `HA_PRIMARY_NAME` set and the stable name already
moved, its database starts read-only and logs `another primary … answers at
<name> and accepts writes`: it takes no writes, and its FreeRADIUS keeps
accounting in its queue, which reaches the new primary after the rejoin. If
the stable name cannot be reached when it starts (link still down), it starts
writable: the Nodes page shows both primaries in red and the
`MultiplePrimaries` alert fires; stop it at once.

To rejoin it:

1. Before starting it, edit its `.env`: `NODE_ROLE=replica` and
   `DB_PRIMARY_HOST` = the stable name (which now points to the new primary).
2. `./scripts/start.sh up -d`, then `./scripts/ha/join-replica.sh` (add `--reseed`
   if it had been a replica before). Its database is replaced by a copy of the
   new primary's.

## When a script refuses

| Message | Meaning | Do |
|---|---|---|
| `runs only on a replica` | `NODE_ROLE` of the running container is `primary` | set `NODE_ROLE=replica` in `.env`, `./scripts/start.sh up -d` |
| `cannot connect to the primary … as root` | network, firewall, `DB_BIND_ADDRESS` or root password | check them on the primary |
| `replication is already configured` | `join-replica.sh` on a configured replica | `repoint.sh` to change primary, or `--reseed` to copy again |
| `still answers and accepts writes` | old primary is up | stop it; `--force` only if it cannot come back |
| `radius-db` log: `another primary … answers at …` | this node was demoted while it was down; its database started read-only | rejoin it as a replica ("Bring the old primary back") |
| `were not applied` | the replica stopped on an SQL error | fix the error, or `promote.sh --force` to promote without those changes |
| `is read-only: it is not a primary` | the target is a replica | promote it first |
| `has changes the new primary does not have` | replica diverged | `join-replica.sh --reseed` |
