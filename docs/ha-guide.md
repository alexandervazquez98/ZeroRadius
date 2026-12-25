# High availability guide: from one server to a multi-site system

This guide takes you from a single ZeroRadius server to a system where every
site keeps authenticating when the central server or the link to it fails, and
where the database can be recovered after a failure or a human error. Follow
it once, top to bottom, when you build the system; afterwards use the
runbooks it links to for each operation.

| You get | How |
|---|---|
| Sites keep authenticating when the primary or the WAN is down | a **replica node** per site, reading a local copy of the database |
| No accounting, access log or syslog lost during an outage | each site queues writes on disk and sends them when the primary is back |
| A replica can take over from a lost primary in minutes | `scripts/ha/promote.sh` + `repoint.sh` ([ha-runbook.md](ha-runbook.md)) |
| Recovery from a wrong `DELETE` or a lost server, to the minute | nightly backups + binlog archive ([backup-runbook.md](backup-runbook.md)) |
| Failures are visible | **Nodes** page, **NTP** and **Backup** indicators in the panel; email alerts and dashboards from a separate monitoring host ([monitoring.md](monitoring.md)) |

## 1. How the system works

```
                     ┌──────────────── primary (site A) ────────────────┐
  admins ──HTTPS──▶  │ panel + backend   MariaDB (writable)   RADIUS     │ ──▶ BACKUP_DIR
                     │ syslog (stores, hash chain)            backups    │     (NAS/file server)
                     └───────▲───────────────▲──────────────────▲───────┘
                 replication │   queued writes│     syslog (HTTPS)│
                     ┌───────┴───────────────┴──────────────────┴───────┐
  site NAS ──RADIUS▶ │ MariaDB (read-only replica)   RADIUS   syslog fwd │  replica (site B, C…)
                     └──────────────────────────────────────────────────┘
```

| | Primary | Replica |
|---|---|---|
| Runs | everything | `db`, `radius`, `syslog` |
| Configuration changes (users, NAS, policies) | made here, in the panel | none: they arrive by replication |
| Authentication | from its database | from its local replica, also when the primary is down |
| Accounting, access log | written locally | queued, written to the primary (waits while it is unreachable) |
| Syslog | stored and hashed | forwarded to the primary (disk queue while unreachable) |
| Backups | yes | optional, its own ([backup-runbook.md](backup-runbook.md) "Backups on a replica"); a promoted replica starts them |

Each node's `.env` describes only that node. There is no central list of
sites: a replica finds the primary through a **stable DNS name**, so a failover
moves one DNS record instead of reconfiguring every site.

## 2. Plan before installing

Decide these once and write them down:

| Item | Example | Notes |
|---|---|---|
| Node names (`NODE_NAME`) | `site-a`, `site-b`, `site-c` | unique per node; shown in Sessions and the access log |
| Stable name of the primary's database (`DB_PRIMARY_HOST`) | `db-primary.example.net` | DNS record you control, short TTL (60 s). Not `/etc/hosts`: the containers do not read it |
| Stable name of the panel | `zeroradius.example.net` | used by admins and by replica syslog (`SYSLOG_FORWARD_URL`) |
| Backup directory | `/mnt/zr-backups` on the primary | mounted from another machine (NFS/SMB) |
| Shared secrets | `MYSQL_*`, `MYSQL_ROOT_PASSWORD`, `DB_REPLICATION_PASSWORD`, `SYSLOG_API_KEY` | **same value on every node** |
| Firewall | TCP 3306 on the primary from replica nodes only | replication and the replicas' queued writes use it |

Every node needs the same ZeroRadius version and a synchronized clock (set
`NTP_SERVER` to see it in the panel).

## 3. Build it

### Step 1: install the primary

Install ZeroRadius as a normal server ([deployment.md](deployment.md) §3)
or, if a server already runs an older version, upgrade it first
([deployment.md](deployment.md) §6.5, "Upgrading an existing server to
v1.10.0"). Then add to its `.env`:

```bash
NODE_ROLE=primary
NODE_NAME=site-a
DB_BIND_ADDRESS=10.0.0.5        # address the replicas connect to
DB_LOCAL_HOST=10.0.0.5          # same value: FreeRADIUS on this node reads it
DB_REPLICATION_PASSWORD=<long random value, same on every node>
HA_PRIMARY_NAME=db-primary.example.net   # same on every node: a demoted primary starts read-only
```

Before setting `DB_BIND_ADDRESS`, restrict TCP 3306 to the replica nodes
([deployment.md](deployment.md) §7): Docker publishes the port around ufw, so
a ufw rule alone does not protect it.

If this server runs plain `docker compose` instead of `./scripts/start.sh`
(no Linux override), `DB_BIND_ADDRESS` publishes nothing: publish MariaDB with
a `docker-compose.override.yml` and leave `DB_LOCAL_HOST` unset
([deployment.md](deployment.md) §6.7).

Start it with `./scripts/start.sh up -d` and point both DNS names
(`db-primary…`, `zeroradius…`) at it.

### Step 2: turn on backups

Mount the backup directory and set it in the primary's `.env`
([backup-runbook.md](backup-runbook.md) "Set it up"):

```bash
BACKUP_DIR=/mnt/zr-backups
```

`./scripts/start.sh up -d backup` takes the first full backup right away. Check
that the **Backup** indicator in the panel header is green.

### Step 3: add each replica site

On each site server, install ZeroRadius and write its `.env` with the same
secrets as the primary, plus:

```bash
NODE_ROLE=replica
NODE_NAME=site-b
DB_PRIMARY_HOST=db-primary.example.net
HA_PRIMARY_NAME=db-primary.example.net
DB_REPLICATION_PASSWORD=<same as the primary>
SYSLOG_FORWARD_URL=https://zeroradius.example.net/api/syslog/ingest
# Only if the panel uses a self-signed certificate (copied to ./certs/primary.crt):
# SYSLOG_FORWARD_TLS_VERIFY=/etc/zr-certs/primary.crt
```

Then start it and copy the database from the primary:

```bash
./scripts/start.sh up -d               # db, radius and syslog only
./scripts/ha/join-replica.sh           # Replica joined: replicating from db-primary.example.net …
./scripts/ha/replication-status.sh     # Status: OK, Lag 0 s
```

Recommended on at least one replica: let it take its own backups, so losing the
primary does not lose them too. Add `COMPOSE_PROFILES=replica-backup` to its
`.env` ([backup-runbook.md](backup-runbook.md) "Backups on a replica").

### Step 4: point each site's NAS at its local node

- Register every NAS **in the primary's panel**, as usual; the replicas receive
  it by replication within seconds. FreeRADIUS needs no restart: a new NAS
  works from its first packet, and secret changes apply within
  `RADIUS_CLIENT_LIFETIME` (60 s).
- On each NAS, use its **site's node** as the first RADIUS server and,
  optionally, another node as the next one. The NAS keeps authenticating
  through the local node when the WAN is down.
- Send each NAS's syslog to its site's node (UDP 514). The site forwards it to
  the primary.

### Step 5: check the whole system

- [ ] Panel: **NTP** and **Backup** indicators green; the **Nodes** page lists every node in green.
- [ ] Every replica: `./scripts/ha/replication-status.sh` exits `0` (`Status: OK`).
- [ ] A user created in the panel can log in on a NAS at each site.
- [ ] Sessions and the access log show logins from each site, with its `NODE_NAME`.
- [ ] Syslog from a NAS at each site appears in the panel's syslog view.
- [ ] `BACKUP_DIR/full/` holds a backup and `BACKUP_DIR/binlogs/` fills over time.

## 4. Run it day to day

| Watch | How | Healthy |
|---|---|---|
| Alerts by email, history | monitoring host ([monitoring.md](monitoring.md)) | no alert email; Grafana dashboards show every node |
| Every node at a glance | **Nodes** page (heartbeat every `HEARTBEAT_INTERVAL`) | all green, same version on every node; yellow = lag, backlog, Status-Server, a version or dictionaries different from the primary's, or dictionaries that do not load; red = no heartbeat for `NODE_STALE_SECONDS`, or two primaries reporting |
| Replication on each replica | `./scripts/ha/replication-status.sh` from monitoring | exit `0`; `1` = not replicating, `2` = MariaDB unreachable |
| Each RADIUS node | Status-Server, `RADIUS_STATUS_SECRET` ([deployment.md](deployment.md) §6.1) | Access-Accept with counters |
| Backups | **Backup** indicator (tooltip says why when red) | green |
| Clock | **NTP** indicator | green |
| Queued writes on a replica | queue directory ([deployment.md](deployment.md) §6.3) | empty |

### Change a dictionary

Upload or edit it in the panel, as with a single server. Replication carries the
change and every replica restarts its `radius-server` by itself, a little after the
primary and one after another. A dictionary that FreeRADIUS does not load changes
nothing: the node keeps the previous ones and turns yellow. Do not copy dictionary
files to the replicas. How it works:
[modules/dictionaries.md](modules/dictionaries.md#how-a-change-reaches-every-node-378).

### Authorize a replica update

After deploying a release on the primary with `scripts/deploy/deploy.sh`, each
replica is updated by an order that a **superadmin** authorizes on the **Nodes**
page (#251). The page shows the update state of every replica and, next to
the button, how long the primary has been healthy on its version.

1. The button **Update to vX.Y.Z** appears for one replica once the primary
   has been green on that version for `UPDATE_SOAK_MINUTES` (default `60`). The
   clock restarts when the primary turns yellow or red. Wait longer when you
   want to cover a peak of traffic: the order is yours to give.
2. Confirm with your password. The order is audited (`update_order_authorize`).
3. Only one replica is updated at a time. While an order is pending or
   running, no other can be created; after a failed or rolled back update, fix
   or retry that node first. A replica that does not start an order within
   `UPDATE_ORDER_TTL_MINUTES` (default `30`) shows `expired`; the button comes
   back. **Cancel update** withdraws a pending order (also with your password).

The page offers nothing until `scripts/deploy/deploy.sh` has recorded the
primary's version, and the rules are enforced by the API, not only by the page.
The replica itself applies the order with its own update agent (#252). A
release flagged replica-incompatible is refused with the reason and a pointer
to the manual update below (#253).

Make every configuration change on the primary. Test a restore now and then
(on a spare server, see "Restore on a new server" in the backup runbook): a
backup you never restored is not proven.

### The staged update, end to end

One release reaches the system in this order. Each step has a gate, and a
failure stops the chain before the next node is touched. The production
checklist, with the checks before and after each step, is
[upgrade-runbook.md](upgrade-runbook.md).

1. **Primary.** On the primary, from its checkout:
   `scripts/deploy/deploy.sh vX.Y.Z` (add `--dry-run` to see the plan). It
   dumps the database when the release has a migration, builds, applies it and
   checks health. A failed check rolls the primary back by itself.
2. **Soak.** The primary must stay green on the new version for
   `UPDATE_SOAK_MINUTES`. Nothing is offered to replicas before that.
3. **Authorization.** A superadmin presses **Update to vX.Y.Z** for one replica
   on the **Nodes** page and confirms with a password (see above).
4. **Agent.** The replica's update agent applies the order and reports the
   result through its heartbeat; a failed check rolls the replica back.
   Install and behavior: [deployment.md](deployment.md) §6.5, "Replica update
   agent".
5. **Next replica.** Repeat step 3, one replica at a time.

The **Nodes** page shows, per replica: `update available` (with the button, or
the reason there is none), `updating`, `updated`, `rolled back`, `failed`,
`expired` or `cancelled`.

### Manual replica update

Some releases cannot be applied by an order. Update the replica by hand when:

- the **Nodes** page says the release "cannot be applied to replicas by an
  update order" (the release is flagged **Replica-incompatible** in the
  CHANGELOG, and `deploy.sh` printed `replicas: manual update required` when
  it ran);
- the update agent is not installed on that replica;
- an order ended `failed` or `rolled back` and you want to apply the release
  yourself.

On the replica, from its checkout:

```bash
git fetch --tags && git checkout vX.Y.Z
bash scripts/start.sh build
bash scripts/start.sh up -d
```

A replica never runs migrations: the schema arrives by replication. For a
flagged release, read its CHANGELOG note first; it says what breaks. Then
check the **Nodes** page: same version as the primary, green, replication
caught up.

### Roll back

- **Primary.** `deploy.sh` rolls back by itself when its health check fails,
  including `alembic downgrade` when the release had a migration. To go back
  later, check out the previous tag and start it with the rollback images:
  `rollback-v<old>` is tagged on every image at each deploy.
- **Replica.** The update agent rolls back by itself on a failed check. By
  hand, check out the previous tag and run `bash scripts/start.sh up -d`.
- **Database.** Nothing restores the dump automatically. If a downgrade fails
  or the data is damaged, restore the pre-deploy dump that `deploy.sh` printed
  (`~/zr-deploy-backups/db-pre-<tag>-<time>.sql.gz`) by following
  [deployment.md](deployment.md) §6.5. Restoring discards what was written
  after the dump, so decide that with the whole team. The restore runs on the
  primary and replicates to every replica like any other write.

## 5. When something fails

| What happened | What the system does | What you do |
|---|---|---|
| WAN to a site is down | the site authenticates from its replica; accounting, access log and syslog wait in its queues | nothing; they drain when the link is back. Check `replication-status.sh` catches up |
| A replica node is down | that site's NAS use their next RADIUS server, if configured | fix and start it; it catches up by itself (`join-replica.sh --reseed` only if it diverged) |
| The primary is down for long, or lost | sites keep authenticating; the panel is unavailable; writes wait in the queues | fail over: stop the old primary, `promote.sh` and `start.sh up -d --no-recreate` on the most up-to-date replica (its site keeps authenticating), move the DNS names, `repoint.sh` on the others ([ha-runbook.md](ha-runbook.md) "Fail over to a replica"). Then turn on backups on the new primary (Step 2) |
| Wrong change or deleted data | it replicates to every site within seconds | `restore.sh --to "<minute before>"` on the primary, then `join-replica.sh --reseed` on each replica ([backup-runbook.md](backup-runbook.md)) |
| The primary and its disk are lost, no replica | — | install a new server, restore from `BACKUP_DIR` ("Restore on a new server"), then re-join the replicas |
| The old primary comes back after a failover | it must not return as primary on its own | rejoin it as a replica ([ha-runbook.md](ha-runbook.md) "Bring the old primary back") |

## Reference

| Topic | Document |
|---|---|
| Every setting, compose files, security notes | [deployment.md](deployment.md) (§2, §6.7, §7) |
| Join, promote, repoint, bring a node back | [ha-runbook.md](ha-runbook.md) |
| Backups, point-in-time restore, error messages | [backup-runbook.md](backup-runbook.md) |
| Monitoring endpoints | [api-reference.md](api-reference.md) |
| Prometheus, Grafana, email alerts | [monitoring.md](monitoring.md) |
