---
goal: Document every supported ZeroRadius deployment variant and the operational levers (env vars, secrets, certs, troubleshooting) needed to keep them healthy.
audience: agent + human
prerequisites:
  - Docker Engine ≥ 24 + Compose v2
  - For Linux override: Linux kernel with support for `network_mode: host`
inputs:
  - .env at the project root
  - certs/ at the project root for TLS
  - host bind ports: 3009, 443, 1812/udp, 1813/udp, 514/udp, **8000 (backend API, loopback only)**
outputs:
  - All 6 containers `healthy` (db, radius, backend, syslog, frontend, backup)
  - GET http://localhost:8000/health → 200
  - GET http://localhost:8000/docs → 200 (Swagger UI)
---

# Deployment

> Everything here is reproducible. There are no undocumented environment
> variables. If you encounter one, it is a bug — file an issue.

## 1. Compose files

| File | Purpose | Use it when |
|---|---|---|
| `docker-compose.yml` | Production-style stack (6 containers incl. `backup`, persistent DB, host-binding 3009/443/1812/1813/514) | Production deployment or full local dev |
| `docker-compose.test.yml` | Ephemeral test stack (no DB volume, 8001 backend, 3307 DB, ephemeral secrets) | Running integration / RADIUS / e2e tests |
| `docker-compose.linux.yml` | Override on top of `docker-compose.yml`: enables `network_mode: host` for the radius container, publishes MariaDB on `DB_BIND_ADDRESS` (default 127.0.0.1):3306 | Linux host where you want the RADIUS container to see host loopback |
| `docker-compose.replica.yml` | Override for an HA replica node: `db`, `radius` and `syslog` run, no panel or backend (§6.7) | Node with `NODE_ROLE=replica` |

Linux variant is auto-selected by `scripts/start.sh` on Linux; the replica
override is added when `NODE_ROLE=replica`.

## 2. Environment variables (canonical list)

> These are the **only** variables the backend reads. Everything else can be
> ignored; legacy or unused names are not tolerated.

| Variable | Purpose | Where it surfaces |
|---|---|---|
| `MYSQL_ROOT_PASSWORD` | MariaDB root password | `docker-compose.yml` → `db` service |
| `MYSQL_DATABASE` | MariaDB database name (e.g. `radius`) | `db` + everything connecting to it |
| `MYSQL_USER` | Application DB user | `db` grants + backend DSN |
| `MYSQL_PASSWORD` | Application DB password | `db` grants + backend DSN |
| `MARIADB_INNODB_BUFFER_POOL_SIZE` | Optional. MariaDB InnoDB buffer pool size (e.g. `4G`; MariaDB size syntax). Default `128M`. Large `syslog_events` tables need a bigger pool for fast Syslog message search; about half of the host RAM is a reasonable start on a dedicated host. Changing it restarts `radius-db` on the next `docker compose up`, which briefly cuts FreeRADIUS off from the database. | `docker-compose.yml` → `db` service `command` |
| `RADIUS_DEBUG` | `yes` runs FreeRADIUS with `-X` and enables the Live Log Viewer. **Logs decrypted PAP passwords** — troubleshooting only. Default `no`. | `radius/docker-entrypoint.sh` |
| `COMPOSE_PROJECT_NAME` | Optional. Compose project whose containers the dashboard lists. Default: detected from the backend container's `com.docker.compose.project` label; if it cannot be detected, no containers are listed. | `backend/app/services/system_health.py` |
| `NTP_SERVER` | Optional. NTP server (`host` or `host:port`) the backend queries with SNTP to show the header NTP indicator. Unset: the indicator shows "not configured" (grey). | `backend/app/services/ntp_status.py` |
| `RADIUS_SERVER_ADDRESSES` | Primary only. Comma-separated IPs (1 to 4) of the ZeroRadius RADIUS nodes as the devices see them. RADIUS shared secret rotation (#271) changes only the device entries pointing to these addresses; empty disables it. | `backend/app/services/radius_secret_rotation.py`, [credential-rotation.md](netdevops/credential-rotation.md#2-radius-shared-secret-rotation) |
| `RADIUS_CLIENT_LIFETIME` | Seconds a NAS client looked up in the `nas` table stays cached. NAS secret changes and deletes apply within this time; new NAS apply on their first packet. Default `60`. | `radius/sites/dynamic-clients`, `radius/docker-entrypoint.sh` |
| `NODE_NAME` | Name of this FreeRADIUS node, stored in `radacct.node_name` and `radpostauth.node_name` and shown in Sessions and the access log. Use a different name on every node. 1-64 letters, digits, `.`, `-` or `_`; the container refuses to start otherwise. Default `node-1`. | `radius/sql`, `radius/docker-entrypoint.sh` |
| `HEARTBEAT_INTERVAL` | Seconds between the node heartbeats each RADIUS node sends to the primary for the Nodes page (§6.7). Default `60`. | `radius/heartbeat.sh` |
| `HEARTBEAT_PORT` | Loopback UDP port of the local heartbeat listener inside `radius-server`. Change it only if `18122` is taken on the host (Linux host network). Default `18122`. | `radius/sites/heartbeat` |
| `DICT_SYNC_INTERVAL` | Seconds between the checks of each RADIUS node for dictionary changes in its local database. Default `30`. | `radius/dictionaries.pl` |
| `DICT_REPLICA_DELAY` | Seconds between the nodes when they apply a dictionary change: the first replica by `NODE_NAME` waits this long, the second one twice as long, and so on. Keep it above `DICT_SYNC_INTERVAL`. `0` applies it at once. Default `60`. | same |
| `NODE_STALE_SECONDS` | Nodes page: a node whose last heartbeat is older is red (unreachable). Default `180`. | `app/services/node_status.py` |
| `NODE_LAG_WARN_SECONDS` | Nodes page: yellow when a replica's replication lag is higher. Default `60`. | same |
| `NODE_BACKLOG_WARN` | Nodes page: yellow when more records wait in a node's queue. Default `100`. | same |
| `UPDATE_SOAK_MINUTES` | Replica updates: minutes the primary must stay green on its version before a superadmin can authorize updating a replica. Default `60`. | `app/services/update_orders.py` |
| `UPDATE_ORDER_TTL_MINUTES` | Replica updates: an order the replica has not started within this time expires. Default `30`. | same |
| `UPDATE_RUNNING_TIMEOUT_MINUTES` | Replica updates: an order still `running` with no result from the replica after this time is marked `failed`, so a dead agent cannot block the other replicas. Default `120`. | same |
| `METRICS_BIND_ADDRESS` | Address the `metrics` profile exporters publish on (9104 MariaDB, 9812 RADIUS); set the address the monitoring host reaches and firewall it ([monitoring.md](monitoring.md)). Default `127.0.0.1`. | `docker-compose.yml` → `mysqld-exporter`, `radius-exporter` |
| `METRICS_DB_USER` / `METRICS_DB_PASSWORD` | Read-only monitoring database account used by `mysqld-exporter`, created on the primary with `scripts/monitoring/create-exporter-user.sh`. Default user `zr_metrics`. | same, `scripts/monitoring/` |
| `METRICS_TOKEN` | Primary only: bearer token Prometheus sends to `/api/metrics`. Unset: the endpoint is disabled (404). | `app/routers/metrics.py` |
| `NODE_ROLE` | HA role of this node (§6.7): `primary` runs the whole stack; `replica` runs `db` (read-only replica), `radius` and `syslog` (forwarding to the primary), without panel or backend. Any other value stops `radius-db`, `radius-server` and `scripts/start.sh` with an error. Default `primary`. | `database/node-role.sh`, `radius/node-db.sh`, `scripts/start.sh` |
| `DB_LOCAL_HOST` | Optional. Database FreeRADIUS reads from. Default: the compose `DB_HOST` (`db`, or `127.0.0.1` with the Linux override). | `radius/node-db.sh` |
| `DB_PRIMARY_HOST` | Database that receives FreeRADIUS writes (accounting, authentication log) through the queue (§6.3). Default on a primary: `DB_LOCAL_HOST`. **Required on a replica.** Use a stable DNS name, not an IP, so a promotion only moves the name. | `radius/node-db.sh` |
| `DB_PRIMARY_PORT` | Optional. Port of `DB_PRIMARY_HOST`. Default `3306`. | `radius/node-db.sh` |
| `HA_PRIMARY_NAME` | Optional, HA nodes (§6.7). Stable DNS name of the primary's database, `host[:port]` (default port `3306`); the same value on every node, kept by `promote.sh`. On every start of a node with `NODE_ROLE=primary`, `radius-db` asks this name which server answers, with the replication account: if another server answers and accepts writes, this node was demoted while it was down and starts read-only. If nobody answers it starts writable. Unset: no check. | `database/node-role.sh` |
| `DB_BIND_ADDRESS` | Optional. Host address MariaDB is published on with the Linux override. Default `127.0.0.1`; on an HA primary use the address replicas connect to, and set `DB_LOCAL_HOST` to the same address. | `docker-compose.linux.yml` |
| `DB_BINLOG_EXPIRE_DAYS` | Optional. Days of MariaDB binary logs kept on every node (replication and promotion need them). Default `7`. | `database/node-role.sh` |
| `DB_REPLICATION_USER` | Optional. MariaDB account replicas use to replicate from the primary. Default `zr_repl`. | `scripts/ha/` |
| `DB_REPLICATION_PASSWORD` | Password of `DB_REPLICATION_USER`. **Required to join, promote or repoint a node** (§6.7); use the same value on every node. | `scripts/ha/` |
| `RADIUS_DYNAMIC_CLIENT_NETWORK` | Source network whose packets are looked up in the `nas` table (IPv4 CIDR). Addresses with no `nas` row are still rejected; narrow it to your management networks to avoid SQL lookups for stray traffic. Default `0.0.0.0/0`. | `radius/sites/dynamic-clients` |
| `RADIUS_STATUS_SECRET` | Shared secret for Status-Server health checks (§6.1). Unset: Status-Server is disabled. Generate with `openssl rand -hex 16`. | `radius/sites/status`, `radius/docker-entrypoint.sh` |
| `RADIUS_STATUS_PORT` | UDP port for Status-Server. Default `18121`. | `radius/sites/status` |
| `RADIUS_STATUS_CLIENT_NETWORK` | Monitoring source network (one IPv4 CIDR) allowed to send Status-Server; other sources get no reply. Default `127.0.0.1/32`. | `radius/sites/status` |
| `SECRET_KEY` | JWT signing key. **Backend crashes at startup if unset.** Generate with `openssl rand -hex 32`. | `app/core/security.py` |
| `ALGORITHM` | JWT algorithm (`HS256`/`HS384`/`HS512` default `HS256`) | same |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | Idle timeout: each access token lives this long and the UI refreshes it while the admin is active (default `30`, max `1440`) | same |
| `SESSION_MAX_HOURS` | Absolute session lifetime: refresh never extends a session past this many hours after sign-in (default `12`, `1`-`24`; the backend refuses to start outside that range) | same |
| `ALLOWED_ORIGINS` | Comma-separated CORS origins (no trailing slash) | `app/main.py` |
| `SYSLOG_API_KEY` | Header sent by the `radius-syslog` container on `POST /syslog/ingest` | `docker-compose.yml` → `syslog.service.api_key` (default `syslog-secret-key` if unset) |
| `SYSLOG_MAX_BUFFER` | Optional. Syslog events the forwarder queues on disk while the backend (or, on a replica, the primary) is unreachable; oldest dropped first. Default `50000`, `1000000` on a replica. | `docker-compose.yml`, `docker-compose.replica.yml` → `syslog` |
| `SYSLOG_FORWARD_URL` | **Required on an HA replica** (§6.7): the primary's syslog ingest through its panel, e.g. `https://zeroradius.example.net/api/syslog/ingest`. Use a stable name, so a promotion only moves the name. | `docker-compose.replica.yml` → `syslog` |
| `SYSLOG_FORWARD_TLS_VERIFY` | Optional. Certificate check for `SYSLOG_FORWARD_URL`: `true` (system CAs, default), `false`, or a CA file such as `/etc/zr-certs/primary.crt` (`./certs` is mounted there). | `docker-compose.replica.yml` → `syslog` |
| `BACKUP_DIR` | Host directory for backups (§6.4), mounted from another machine (NFS/SMB). Default `./backups`. | `docker-compose.yml` → `backup` |
| `BACKUP_TIME` | Daily full backup time, `HH:MM` UTC. Default `02:30`. | `scripts/backup/zr-backup.sh` |
| `BACKUP_RETENTION_DAYS` | Days of full backups (and their binlogs) kept; the newest is never deleted. Default `7`. | same |
| `SERVER_FILES_MAX_MB` | Largest encrypted copy of the server files, in MB; a larger one is not stored and the panel warns. Default `50`. See [backup-runbook.md](backup-runbook.md#server-files). | same |
| `BACKUP_BINLOG_INTERVAL` | Seconds between binlog copies: the most changes lost if the primary's disk is lost. Default `300`. | same |
| `BACKUP_MAX_AGE_HOURS` | Panel alert when the last successful full backup is older. Default `26`. | `app/services/backup_status.py` |
| `BACKUP_BINLOG_MAX_AGE_MINUTES` | Panel alert when binlogs were not copied for longer. Default `30`. | same |
| `DISABLE_DOCS` | When `true` removes Swagger/ReDoc | `app/main.py` |

### Non-secret test variables (`.env.test.example`)

`DATABASE_URL`, `TEST_DATABASE_URL`, `RADIUS_HOST`, `RADIUS_PORT` are read by
the **test harness only**; the production backend ignores them.

### Generating secrets

```bash
openssl rand -hex 32             # SECRET_KEY
openssl rand -hex 16             # MYSQL_PASSWORD, MYSQL_ROOT_PASSWORD, SYSLOG_API_KEY
```

## 3. Bring-up

### 3.1 First-time install

```bash
git clone https://github.com/alexandervazquez98/ZeroRadius.git
cd ZeroRadius
cp .env.example .env
$EDITOR .env                      # fill secrets
docker compose up -d --build
docker compose ps --format json | jq -r '(.Services // .[]) | .Service + "\t" + .Health'
docker exec -it radius-backend python -m scripts.seed_admin \
    --username admin --password "$(openssl rand -hex 12)"
```

### 3.2 Stack variants

```bash
# Production-style main stack (6 containers, persistent volume)
docker compose up -d --build

# Linux networking override (host net on radius)
docker compose -f docker-compose.yml -f docker-compose.linux.yml up -d --build

# Ephemeral test stack
docker compose -f docker-compose.test.yml up -d --build

# Tear down
docker compose down                 # preserves db_data
docker compose down -v              # destroys db_data too
```

`scripts/start.sh` wraps the Linux variant detection.

## 4. TLS / certificates

| Mount | Source | Purpose |
|---|---|---|
| `./radius/certs/` → `/etc/freeradius/certs` | in-repo (regenerated on `docker compose up`) | Self-signed CA + server cert + DH params (FreeRADIUS EAP) |
| `./radius/certs/` → `/app/radius-certs` | same | Backend can serve the CA cert for download (`/nas` shows the CA URL) |
| `./certs/` → `/etc/nginx/certs` | user-supplied (see below) | TLS cert + key for the frontend Nginx (loaded as `server.crt` / `server.key` by `frontend/nginx.conf`) |

Frontend certs are **generated on the host** (not inside the container)
into `./certs/server.crt` + `./certs/server.key`, which are then mounted into
the frontend container. Run the helper before the first `docker compose up`:

```bash
# Self-signed for dev — auto-detects the host IP for the SAN:
python generate_certs.py
```

Or generate them by hand:

```bash
mkdir -p certs
openssl req -x509 -newkey rsa:4096 -nodes -sha256 \
    -keyout certs/server.key -out certs/server.crt \
    -days 365 -subj "/CN=localhost" \
    -addext "subjectAltName=DNS:localhost,IP:127.0.0.1"
```

The filenames are part of the contract: `frontend/nginx.conf` loads
`server.crt` / `server.key`, so the files in `./certs/` **must** be named
that way. Do not rename them to `nginx.crt` / `nginx.key` — that is the
old, broken naming (Issue #79).

To pin a specific SAN IP (e.g. for CI or multi-NIC hosts), set `SERVER_IP`
in the environment before running `generate_certs.py`:

```bash
SERVER_IP=10.0.0.5 python generate_certs.py
```

If the host IP cannot be detected, `generate_certs.py` falls back to
`127.0.0.1` and prints a warning. For production, replace the self-signed
pair with Let's Encrypt or your CA's certs.

## 5. Backend admin bootstrap

After the stack is healthy, the first superadmin must be seeded:

```bash
docker exec -it radius-backend python -m scripts.seed_admin \
    --username admin \
    --password "<your-strong-bootstrap-password>"
```

The first login will be forced into a password change.

To skip seeding (when an admin already exists or for CI), skip the step; the
backend will still start, you just won't be able to log in without an admin
account.

## 6. Operations

### 6.1 Health checks

| Service | Endpoint / command |
|---|---|
| `db` | `mysqladmin ping` inside the container (10s interval) |
| `radius` | UDP probe: `nc -z -u -w2 127.0.0.1 1812` via `healthcheck` (Linux); RADIUS auth binds UDP, not TCP |
| `backend` | `python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"` (10s interval) |
| `syslog` | no explicit healthcheck; observed via log volume |
| `frontend` | no explicit healthcheck; observed via `nginx -t` |

Outside Docker:

```bash
curl -sS http://localhost:8000/health
curl -sS http://localhost:8000/system/health/containers   # admin only
curl -sS http://localhost:8000/system/health/resources    # admin only
```

> The backend listens on `127.0.0.1:8000` only (loopback). For browser access
> (Swagger UI at `/docs`, OpenAPI at `/openapi.json`) the operator's shell
> can reach the API directly; remote hosts must go through the frontend
> nginx proxy on `:443`.

#### Status-Server (RFC 5997)

With `RADIUS_STATUS_SECRET` set, each FreeRADIUS node answers Status-Server
on UDP `RADIUS_STATUS_PORT` (default `18121`) with its statistics, so
monitoring can check a node without fake logins. Only
`RADIUS_STATUS_CLIENT_NETWORK` (default `127.0.0.1/32`) may query it; packets
from other sources get no reply, and NAS secrets do not work on this port.
Without the secret the port is closed and the log says
`Status-Server disabled`.

```bash
echo "Message-Authenticator = 0x00, FreeRADIUS-Statistics-Type = 0x1f" | \
  docker exec -i radius-server radclient -x 127.0.0.1:18121 status "$RADIUS_STATUS_SECRET"
```

The reply is an Access-Accept with counters such as
`FreeRADIUS-Total-Access-Requests`, `FreeRADIUS-Total-Access-Accepts` and
`FreeRADIUS-Total-Accounting-Requests`. The port is reachable from other hosts
only with the Linux host-network variant (`docker-compose.linux.yml`); the
bridge variant does not publish it.

> The frontend nginx resolves `backend` through Docker's embedded DNS
> (`resolver 127.0.0.11`, cached 10 s) on each request, so recreating or
> rebuilding the backend container does not require restarting the frontend.
> This needs the frontend on a user-defined Docker network (the compose default
> network is one). Running `frontend/nginx.conf` outside Docker needs a
> different `resolver` address.

### 6.2 Logs

```bash
docker compose logs -f --tail=200 backend
docker compose logs -f --tail=200 radius | grep -E 'Access-(Accept|Reject) Id'
docker exec radius-server tail -F /var/log/freeradius/radius.log
```

### 6.3 SQL write queue (store and forward)

FreeRADIUS does not write accounting (`radacct`) or the authentication log
(`radpostauth`) to SQL directly. It appends each record to a queue file and
answers the NAS; the `buffered-sql` virtual server then writes the records to
SQL, normally within a second or two. If the database is down, records stay
queued and are retried every 10 seconds, so nothing is lost and NAS
accounting keeps being acknowledged. Authentication itself still needs the
database.

- Location: `/var/log/freeradius/radacct/buffer/{acct,postauth}` in
  `radius-server`, on the `radius_buffer` named volume, so queued records
  survive a container restart or recreation.
- Credentials (`User-Password`, CHAP, MS-CHAP, EAP) are never written to the
  queue.
- An empty directory means everything reached SQL. Check the backlog with:

```bash
docker exec radius-server sh -c 'ls -l /var/log/freeradius/radacct/buffer/*'
```

On an HA replica (§6.7) the queue is written to `DB_PRIMARY_HOST`, so it also
holds records while the link to the primary is down.

Code: `radius/mods/buffer`, `radius/policy.d/postauth_buffer`,
`radius/sites/buffered-sql`.

### 6.4 Backups

The `backup` service (primary only) takes a nightly full backup with
`mariadb-backup` and copies the binary logs every `BACKUP_BINLOG_INTERVAL`
seconds to `BACKUP_DIR`, so the database can be restored to any minute those
copies cover:

```bash
./scripts/backup/restore.sh --to "2026-12-05 14:31"         # plan only
./scripts/backup/restore.sh --to "2026-12-05 14:31" --yes   # restore (UTC)
```

Mount `BACKUP_DIR` from another machine: a backup on the server's own disk is
lost with the server. The **Backup** indicator in the panel header turns red
when a backup fails or is too old. Setup, restore steps and messages:
[backup-runbook.md](backup-runbook.md).

A one-off logical dump still works for moving data between installs:

```bash
docker exec radius-db sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mariadb-dump -uroot \
    --single-transaction --routines --triggers "$MYSQL_DATABASE"' > backup-$(date +%F).sql
```

### 6.5 Upgrades

Use the same compose files the server runs today. `scripts/start.sh` adds
`docker-compose.linux.yml` on Linux (host networking for `radius`), so do not
switch a server started with plain `docker compose` to `start.sh` during an
upgrade: that also changes its networking. Below, `$DC` stands for that
command, for example:

```bash
DC="docker compose"                      # plain docker-compose.yml
DC="bash scripts/start.sh"               # servers started with start.sh
```

General procedure:

```bash
git fetch --tags && git checkout vX.Y.Z  # or: git pull --ff-only on main
$DC build --pull                         # rebuild with latest base images
$DC up -d backend                        # applies migrations at start
$DC up -d                                # everything else
docker exec radius-backend python -m scripts.alembic current   # check the revision
```

- The backend runs `alembic upgrade head` itself at start (log line
  `Alembic migrations applied successfully`). Do **not** also run it by hand
  right after `up`: the two runs can collide. Check with `current` instead.
- When a release adds columns or tables that FreeRADIUS writes (for example
  `node_name`, `node_heartbeats`), `up -d backend` must come before the full
  `up -d`: FreeRADIUS must not write a column that does not exist yet.
- `up -d backend` also recreates `radius-db` when its configuration changed
  (it is a dependency), and so does any edit to `.env` (`radius-db` reads it
  with `env_file`). Either briefly cuts FreeRADIUS off from the database: do
  it in a maintenance window.

#### Automated deploy on the primary (`scripts/deploy/deploy.sh`)

Step-by-step checklist for production, with the checks before and after each
node: [upgrade-runbook.md](upgrade-runbook.md).

The primary can apply a release with one command that does
the steps above, checks the result and rolls back on its own (#250). Replicas
are not updated by it.

```bash
cd ~/zeroradius
export DEPLOY_COMPOSE="$DC"                        # how this server's stack is started
scripts/deploy/deploy.sh --dry-run v1.13.0         # plan only: versions, migration, dump path
scripts/deploy/deploy.sh v1.13.0                   # asks for confirmation; --yes skips it
```

It refuses (exit 2, nothing changed) on a replica, on a checkout with
uncommitted changes, while another deploy runs, or for a tag that is missing,
already running or older.

It also refuses when the compose command (`DEPLOY_COMPOSE`, or
`bash scripts/start.sh`) uses other compose files, or the same ones in another
order, than the label `com.docker.compose.project.config_files` of the running
containers (#384), because it would recreate them with a different
configuration. The message shows both lists and the `DEPLOY_COMPOSE` value to
use; `--dry-run` fails the same way. For a deliberate change, set
`DEPLOY_ALLOW_COMPOSE_CHANGE=1`. A container that compose does not recreate
keeps its old label, so one stack can hold several lists: a command set
explicitly in `DEPLOY_COMPOSE` that matches one of them continues with a
warning, and the default command stops. Without a label it only warns. A wrapper command is run once with `docker` replaced by a function
that prints its arguments; the check reads the current checkout, before the
release is checked out. Otherwise:

1. When the release adds a migration, it dumps the database to
   `DEPLOY_BACKUP_DIR` (default `~/zr-deploy-backups`, mode 600;
   `syslog_events` left out unless `DEPLOY_BACKUP_SYSLOG=yes`).
2. Tags the running images `rollback-v<running version>`.
3. Checks out the tag and builds; a failed build leaves the running version
   untouched. Starts the backend first when there is a migration, then the
   rest. The containers of the optional modules (`radius-oxidized`,
   `radius-ansible`) are started but not waited for, in the deploy and in the
   rollback: the backend stops them while their module is disabled. When
   `radius-ansible` exists, its image is tagged, built, updated and rolled
   back with the others, even if `COMPOSE_PROFILES` does not include
   `netdevops`; a server without that container does not get one.
4. Health gate, for up to `DEPLOY_HEALTH_TIMEOUT` seconds (default 300):
   containers running and not unhealthy, backend `/health` ok, app version
   equal to the tag, Alembic at the release head, Status-Server answering
   (unless disabled), and a heartbeat from this node carrying the new version.
5. If the gate fails: with a migration it first runs `alembic downgrade` to
   the revision from before the deploy, then puts the rollback images back as
   `latest`, restores the previous checkout and starts the stack without
   building. It never restores the dump by itself: if the downgrade fails it
   stops and prints the dump path. After the previous release is started, the
   same health gate runs on it (#384), for up to `DEPLOY_HEALTH_TIMEOUT` again.
6. When the gate passes it records the release (node, version, tag, commit SHA)
   in the `deployments` table. The Nodes page reads it to offer replica updates
   ([ha-guide.md](ha-guide.md) "Authorize a replica update"); a failed write only
   prints a warning and does not change the result. When the tag's CHANGELOG
   section has a `**Replica-incompatible:** <reason>` line
   ([releasing.md](releasing.md)), the reason is printed in the plan and at the
   end, and stored with the record: replica update orders for that release are
   refused and the replicas are updated by hand.

The last line says what happened: `RESULT: deployed ...` (exit 0),
`RESULT: rolled_back to ...: <failed check>` (exit 3, the previous release is
healthy), `RESULT: rolled_back_unhealthy to ...: <failed check>; still failing:
<services and checks>` (exit 1, the previous release was restored but it is not
healthy) or `RESULT: failed: ...` (exit 1, read the lines above it).

- Run it inside `tmux` (or with `nohup ... > deploy.log`): Ctrl-C, `SIGTERM`
  or a dropped SSH session after the images were tagged makes it roll back
  (`RESULT: rolled_back to ...: interrupted (SIGHUP)`), which you then have
  to start again.
- The gate waits for a heartbeat on the new version, so
  `DEPLOY_HEALTH_TIMEOUT` must be at least `HEARTBEAT_INTERVAL` + 60 s; it
  refuses to start otherwise.
- The app version is read from the backend's `/health`, that is from the
  running process: the backend bind-mounts the checkout, so its files show the
  new release as soon as the tag is checked out.
- Restoring the pre-deploy dump is manual, with the stack running on the
  previous release (writes since the dump are lost):

  ```bash
  gzip -dc ~/zr-deploy-backups/db-pre-vX.Y.Z-<time>.sql.gz \
    | docker exec -i radius-db sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mariadb -uroot "$MYSQL_DATABASE"'
  ```

- A migration that failed half-way on MariaDB (DDL is not transactional) is
  not undone by the downgrade when Alembic never recorded it; restore the dump
  in that case.

#### Replica update agent (`scripts/deploy/update-agent.sh`)

A replica applies a release by itself, but only when a superadmin ordered it
for that node on the primary (#251, #252). The agent is a systemd timer on
the replica host, outside the compose stack it updates, so `up -d` never
restarts it. It has no network listener and the panel gains no remote
execution capability: the primary only writes an `update_orders` row, and the
agent acts only on a row addressed to its own `NODE_NAME` that it validates
itself. Docker access stays local to the agent. Without an order it does
nothing.

What one run does (every 30 s):

1. Reads the latest `pending` or `running` order for this node from the local
   replicated database, together with `ha_beacon.beat_at`. An order whose
   `expires_at` is not after the beacon is expired and ignored (both times
   are the primary's clock, never the replica's).
2. `pending`: accepts it only if the tag matches `vX.Y.Z`, the version is the
   tag without `v`, the tag exists in `origin` and resolves to the recorded
   commit SHA, the checkout is clean, and its compose command uses the same
   compose files as the running containers (#384, as on the primary; override
   with `DEPLOY_ALLOW_COMPOSE_CHANGE=1` in the unit). It writes `<id>:claim` to
   `.update-agent/report`; the primary moves the order to `running` after the
   next heartbeat. A refused order is reported `failed` and nothing else
   changes.
3. `running` with the claim: tags the running images as `rollback-v<old>`,
   checks out the tag, builds, `up -d --wait`, then the health gate:
   containers running and not unhealthy, replication IO/SQL running with a lag
   below `UPDATE_AGENT_MAX_LAG`, Status-Server answering, and a heartbeat from
   this node on the new version. No migration or downgrade runs on a replica:
   the schema arrives by replication.
4. A failed gate, or a stop signal, rolls back to the rollback images and the
   previous checkout. A crash or reboot in the middle leaves
   `.update-agent/progress` (written once the rollback images are tagged, with
   the order, versions and image names); the next run rolls back before
   anything else, even if the lock of the killed run is still there (a lock
   whose pid is gone is reclaimed). A progress file that cannot be read is
   reported `failed` and moved to `.update-agent/progress.bad`; if the
   rollback images it names are missing, the order is reported `failed` and the
   progress file is cleared. A failed `git fetch` is not a refusal: the run
   exits 1 without a report and tries again on the next tick.

Install (once per replica, from its checkout, as the operator who is in the
`docker` group):

```bash
cd ~/zeroradius
sudo scripts/deploy/install-update-agent.sh
bash scripts/start.sh up -d      # as the operator: recreates radius if it lacks the .update-agent mount
systemctl status zr-update-agent.timer
journalctl -u zr-update-agent -n 50
```

The `start.sh up -d` step matters: the replica overlay mounts `./.update-agent`
read-only into the `radius` container, and only a container created from that
overlay has the mount. Without it the claim never reaches the heartbeat and the
order expires. A replica updated by hand to an agent-capable release already
has it (compose then reports `radius-server Running` and recreates nothing);
check with
`docker inspect -f '{{range .Mounts}}{{.Destination}} {{end}}' radius-server`,
which must list `/var/lib/zr-update`. Docker creates the directory as root when
the container starts before the installer runs; the installer gives it to the
operator. The installer prints the same command, and refuses a checkout path
with characters outside `A-Za-z0-9._/-`.

Remove it with `sudo scripts/deploy/install-update-agent.sh --uninstall`
(`.update-agent/` stays). The installer refuses on a primary. A run by hand,
`scripts/deploy/update-agent.sh --dry-run`, prints what it would do.

Reading the log: a run with nothing to do prints nothing, or one line while it
waits. A run that did something ends with `RESULT: ...` (exit 0 claimed or
updated, 3 rolled back, 1 failed, 2 refused). The same outcome shows on the
primary's Nodes page, from the `update_state` the replica sends in its
heartbeat:

| Report | Meaning |
|--------|---------|
| `claim` | The agent validated the order and waits for the primary to mark it `running`. |
| `succeeded` | Updated, health gate passed. |
| `rolled_back` | The gate failed (or the run was interrupted); the previous release is running again. The `RESULT` line and the journal say which check failed. |
| `failed` | The order was refused (bad tag, unknown tag, SHA mismatch, another node's version, dirty checkout, other compose files), the build or image tagging failed, or the rollback itself failed (then check the stack by hand: `.update-agent/progress` is kept and the next run retries the rollback). |

Settings (environment of the unit; defaults in the script header):
`UPDATE_AGENT_COMPOSE` (default `bash scripts/start.sh`, which applies the
replica overlay; a command with spaces is quoted as
`Environment="UPDATE_AGENT_COMPOSE=docker compose -f ... -f ..."`),
`DEPLOY_ALLOW_COMPOSE_CHANGE`, `UPDATE_AGENT_HEALTH_TIMEOUT` (300 s, at least
`HEARTBEAT_INTERVAL` + `UPDATE_AGENT_HEARTBEAT_MARGIN`, else the run is
refused), `UPDATE_AGENT_POLL_INTERVAL`, `UPDATE_AGENT_MAX_LAG`.

The agent and the primary runner share a lock with `.deploy.lock`: while a
deploy runs on the same checkout the agent refuses to start.

**First agent-capable release.** The radius image of releases before the agent
does not send the report, so the first release that contains the agent must be
installed on each replica by hand (`bash scripts/start.sh` after checking out
the tag), then run the installer. From the next release on, the order and the
agent do the update.

#### Upgrading to v1.10.0 (manual)

v1.10.0 brings the HA work. A single server keeps working as before
(`NODE_ROLE` defaults to `primary`; replicas and monitoring are opt-in), but
the upgrade restarts the database and adds a backup service. Plan about
15 minutes of maintenance; RADIUS is cut off from the database for a few
seconds while `radius-db` restarts.

1. **Back up and keep rollback images** (the tags let you go back without
   rebuilding):

   ```bash
   umask 077         # the dump and the .env copy hold password hashes and secrets
   docker exec radius-db sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mariadb-dump -uroot \
       --single-transaction --routines --triggers "$MYSQL_DATABASE"' \
       | gzip > ~/zr-before-v1.10.0-$(date +%F).sql.gz
   cp .env ~/zr-env-before-v1.10.0
   for c in radius-backend radius-frontend radius-server radius-syslog; do
       img=$(docker inspect -f '{{.Config.Image}}' "$c")
       docker tag "$img" "${img%%:*}:rollback-v1.9.0"
   done
   docker exec radius-backend python -m scripts.alembic current   # i0123da on v1.9.0
   ```

   On a large `syslog_events` table, add
   `--ignore-table="$MYSQL_DATABASE".syslog_events` to the dump to keep it
   fast; syslog then cannot be restored from this dump.

2. **Get the release:** the latest `v1.10.x` tag (`git tag -l 'v1.10.*'`).
   The `v1.10.0` tag itself still has the old `.env.example`, which lacks
   `SYSLOG_API_KEY` and `RADIUS_STATUS_SECRET`; on it, compare step 3 against
   `git show origin/main:.env.example` instead.

   ```bash
   git fetch --tags && git checkout v1.10.1
   ```

3. **Complete `.env`.** List the settings `.env.example` has and your `.env`
   lacks:

   ```bash
   comm -13 <(grep -oE '^[A-Z][A-Z0-9_]*=' .env | sort -u) \
            <(grep -oE '^#? ?[A-Z][A-Z0-9_]*=' .env.example | tr -d '# ' | sort -u)
   ```

   Every new setting has a working default; set at least these on a single
   server:

   | Setting | Why |
   |---|---|
   | `BACKUP_DIR` | the new `backup` service writes there; default `./backups` is the server's own disk. Mount a directory from another machine first ([backup-runbook.md](backup-runbook.md) "Set it up") |
   | `SYSLOG_API_KEY` | if unset, the syslog ingest is not checked (`openssl rand -hex 16`) |
   | `RADIUS_STATUS_SECRET` | if unset, the Nodes page shows Status-Server `disabled` (`openssl rand -hex 16`) |
   | `NTP_SERVER` | if unset, the NTP indicator shows "not configured" |
   | `BACKUP_TIME` | optional: the daily full backup runs at this time **in UTC** (default `02:30`); it uses one CPU core for several minutes on a large database, so pick a quiet hour in local time |

   Keep `NODE_NAME` as it is: it is already stored in Sessions and the access
   log, and it derives the MariaDB `server_id`.

4. **Build and start the backend first:**

   ```bash
   $DC build --pull
   $DC up -d backend              # or: $DC up -d backend syslog (see below)
   docker logs radius-backend 2>&1 | grep -E "Alembic migrations applied|ERROR"
   docker exec radius-backend python -m scripts.alembic current   # j0123db (head)
   ```

   This restarts `radius-db` with binary logging on (GTID, kept
   `DB_BINLOG_EXPIRE_DAYS`, default 7 days: plan the disk space) and applies
   migrations `h0123d9` (tables `node_heartbeats`, `ha_beacon`) and `j0123db`
   (merge, no changes).

   If step 3 set `SYSLOG_API_KEY` for the first time, start `syslog` together
   with the backend (`$DC up -d backend syslog`): the new backend checks the
   key at once, while the v1.9.0 forwarder keeps sending the default one and
   holds rejected events only in memory, so they are lost when step 5
   recreates it. The new forwarder sends the right key and queues on disk.

5. **Start the rest:**

   ```bash
   $DC up -d
   $DC ps            # radius-backup is new; all services Up / healthy
   ```

   `radius-server` and `radius-syslog` are recreated (heartbeat, disk queue on
   the new `syslog_spool` volume) and `radius-backup` takes the first full
   backup right away. It can take several minutes on a large database: the
   file stays `BACKUP_DIR/full/*.mbstream.gz.partial` until
   `docker logs radius-backup` shows `Full backup done`.

6. **Check:**

   - [ ] The sidebar shows `v1.10.0`; you can log in.
   - [ ] **Nodes** page: one node, `primary`, green (after up to
         `HEARTBEAT_INTERVAL`, 60 s).
   - [ ] **Backup** indicator green; `docker logs radius-backup` shows
         `Full backup done` and `BACKUP_DIR/full/` holds the file.
   - [ ] A NAS user can log in; Sessions and the access log show it.
   - [ ] Syslog from a NAS keeps arriving in the Syslog view.

**Rolling back to v1.9.0.** v1.9.0 does not know revision `j0123db` and its
backend refuses to start on it, so undo the migrations first, while the
v1.10.0 backend still runs:

```bash
docker exec radius-backend python -m scripts.alembic downgrade g0123d8
git checkout v1.9.0
for c in radius-backend radius-frontend radius-server radius-syslog; do
    img=$(docker inspect -f '{{.Config.Image}}' "$c"); img=${img%%:*}
    docker tag "$img:rollback-v1.9.0" "$img:latest"
done
$DC up -d --remove-orphans      # removes radius-backup; v1.9.0 re-applies i0123da (no change)
```

`downgrade g0123d8` drops `node_heartbeats` and `ha_beacon`; nothing else
loses data. If the backend cannot start at all, restore the dump from step 1
instead.

`scripts.alembic` is a thin wrapper that forwards every argument to
`alembic.command.<subcommand>`, so `python -m scripts.alembic current`,
`history`, `downgrade -1`, `revision --autogenerate ...` and the rest of
the Alembic surface also work.

**First-deploy note (issue #75):** on a brand-new database initialized
from `database/init.sql`, the backend startup hook automatically detects
that `alembic_version` is empty / missing and stamps at head instead of
running the chain. Run `python -m scripts.alembic stamp head` by hand only
if you bypass the backend startup (e.g. when the container is stopped).

The Alembic chain is idempotent; **never** edit migrations that have been
applied to a deployed environment.

### 6.6 Rotating secrets

`SECRET_KEY` rotation invalidates **all** existing JWTs; users must log in again.

```bash
NEW_SECRET=$(openssl rand -hex 32)
sed -i.bak "s|^SECRET_KEY=.*|SECRET_KEY=$NEW_SECRET|" .env
unset NEW_SECRET
docker compose up -d backend              # rolling restart
```

### 6.7 HA: primary and replica nodes

> Building a multi-site system for the first time? Follow the
> [HA guide](ha-guide.md) end to end; this section is the reference.

A site can run a **replica node**: MariaDB as an asynchronous, read-only GTID
replica of the primary, and FreeRADIUS reading from it. NAS at that site keep
authenticating when the primary or the link to it is down. Each node's `.env`
describes only that node; there is no central list of sites.

| | Primary (`NODE_ROLE=primary`, default) | Replica (`NODE_ROLE=replica`) |
|---|---|---|
| Containers | all | `db`, `radius` and `syslog` (`docker-compose.replica.yml`) |
| MariaDB | binlog with GTID | binlog with GTID, `read_only` |
| FreeRADIUS reads | local database | local replica |
| FreeRADIUS writes | queue → local database | queue → `DB_PRIMARY_HOST` |
| Admin panel, backend | yes | no: configuration changes are made on the primary |
| Syslog | received and stored (hash chain) | received and forwarded to the primary; queued on disk while it is unreachable |
| Backups (§6.4) | nightly full backup + binlog copies to `BACKUP_DIR` | optional, its own (`COMPOSE_PROFILES=replica-backup`, [backup-runbook.md](backup-runbook.md)); a promoted replica starts them |

Both roles keep a binary log with `log_slave_updates`, so a replica can be
promoted. `server_id` is derived from `NODE_NAME`, which must therefore be
different on every node.

Replica `.env` (besides the usual secrets, which match the primary's):

```bash
NODE_ROLE=replica
NODE_NAME=site-b
DB_PRIMARY_HOST=db-primary.example.net   # stable name of the primary
SYSLOG_FORWARD_URL=https://zeroradius.example.net/api/syslog/ingest   # primary's panel, stable name
```

NAS at a replica site send syslog to their local node, as on a primary. Its
forwarder posts the events to the primary's ingest (`SYSLOG_FORWARD_URL`,
same `SYSLOG_API_KEY`); only the primary stores and hashes syslog, so the hash
chain has one writer. While the primary is unreachable the events wait in the
forwarder's disk queue (volume `syslog_spool`, up to `SYSLOG_MAX_BUFFER`
events, oldest dropped first) and are sent in arrival order when it is back.
They keep the time they were received at the site; in the chain they come
after what the primary stored meanwhile. If the panel uses a self-signed
certificate, copy it to `./certs/primary.crt` on the replica and set
`SYSLOG_FORWARD_TLS_VERIFY=/etc/zr-certs/primary.crt`.

On the primary set `DB_BIND_ADDRESS` so replicas can reach MariaDB (§7), and
`DB_LOCAL_HOST` to the same address: with the Linux override MariaDB is then
published only on that address, not on the `127.0.0.1` FreeRADIUS reads from.

`DB_BIND_ADDRESS` is read only by `docker-compose.linux.yml`, which
`scripts/start.sh` adds on Linux. A primary started with plain `docker compose`
(base file only) publishes no database port. There, publish it with a
`docker-compose.override.yml` next to `docker-compose.yml`, which plain
`docker compose` loads by itself (it is git-ignored):

```yaml
services:
  db:
    ports:
      - "${DB_BIND_ADDRESS}:3306:3306"
```

and leave `DB_LOCAL_HOST` unset: FreeRADIUS keeps reading the database as `db`
on the compose network. Pointing it at the published address would send its
queries through the 3306 firewall rule, which drops them. Do not mix the two
ways of starting the stack: `scripts/start.sh` passes its files with `-f`, so
Compose ignores `docker-compose.override.yml`.

Joining a replica, failing over and repointing replicas are done with the
scripts in `scripts/ha/`, following the [HA runbook](ha-runbook.md).

The **Nodes** page of the panel (admin) shows every node with its last
heartbeat, replication lag, queue backlog and Status-Server result: green,
yellow (lag, backlog or Status-Server above the thresholds) or red (no
heartbeat for `NODE_STALE_SECONDS`). Each RADIUS node sends the heartbeat every
`HEARTBEAT_INTERVAL` seconds through its write queue, so a site cut off from
the primary turns red and its queued heartbeats arrive when the link is back.
Nodes appear after their first heartbeat; there is nothing to register. The
replication lag is measured from a timestamp the primary writes every 10 s,
so it has a resolution of about 10 s. Set `RADIUS_STATUS_SECRET` on every node
to see the Status-Server result (otherwise `disabled`).

Above the node list, the **Latest backup** card (#199) shows the last full
backup (result, start, end, duration, size and file), the last binlog copy and
the next scheduled full backup from `BACKUP_TIME`, in UTC and local time. It
turns red with the reasons when the backup status is in alert (same as the
header Backup indicator). Click a node's name for its **details**: status and
reasons, first seen, last heartbeat sent and received, seconds since the last
one with `NODE_STALE_SECONDS`, replication lag with `NODE_LAG_WARN_SECONDS`
(`n/a` on the primary), write queue backlog with `NODE_BACKLOG_WARN`, the
Status-Server result and, on the primary, the latest full backup. The page is
read-only: nothing in it changes the topology.

For history, dashboards and email alerts (node down, replication lag, queue
growing, backup failure), run the monitoring stack on a separate host and the
`metrics` profile on every node: [monitoring.md](monitoring.md).

Check replication and its lag on a node with:

```bash
./scripts/ha/replication-status.sh      # Role, IO/SQL threads, Lag, GTID position, Status
```

It exits `0` on a primary or a replicating replica, `1` when a replica is not
replicating (thread stopped, error, or replication not configured) and `2`
when MariaDB cannot be queried, so monitoring can call it.

While the primary is unreachable, a replica answers authentication from its
replica and queues accounting and the authentication log (§6.3); the backlog
drains when the primary is back. Expect up to about 30 seconds before the
queue writes again (FreeRADIUS waits that long after a failed connection) and
up to 10 seconds before the replica reconnects and catches up (the connect
retry `join-replica.sh` sets); `replication-status.sh` shows `Connecting` meanwhile. Do not run a replica with `RADIUS_DEBUG=yes`
during an outage: in debug mode FreeRADIUS handles one request at a time, and
the queue retrying the primary delays every authentication.

## 7. Security implications

- **`/var/run/docker.sock` is mounted into `radius-backend`.** This is required
  for the WebSocket Live Log Viewer (`/system/logs/stream`), which reads
  `radius-server` container stdout via the Docker SDK. Treat the backend
  process as root-equivalent inside the stack. If you cannot accept this:
  run the backend out-of-band and remove that mount; the viewer endpoint
  will return 503.
- **`DISABLE_DOCS=true`** removes `/docs` and `/redoc` from the prod build.
  Always set this in production.
- **`ALLOWED_ORIGINS`** must list the exact origin(s) used by the frontend
  (including the scheme). `*` is not supported.
- **`SYSLOG_API_KEY`** is shared between `rsyslog/Dockerfile` env and the
  backend (`app/services/syslog_integrity.py`). Rotating requires
  redeploying both containers in step.
- **HA primary (`DB_BIND_ADDRESS`).** Publishing MariaDB beyond loopback lets
  replicas replicate and FreeRADIUS on replica sites write their queue to the
  primary. Allow port 3306 only from the replica nodes (firewall or site VPN);
  never publish it to untrusted networks. Docker publishes ports with DNAT
  rules ahead of the host's `INPUT` chain, so **ufw rules do not filter a
  published port**: filter it in the `DOCKER-USER` chain, and add the rules
  before setting `DB_BIND_ADDRESS`, or the port is open until they exist.
  Example for primary `10.0.0.5` and one replica `10.0.0.6` (one `RETURN`
  line per replica; `-I` inserts at the top, so the `DROP` goes in first):

  ```bash
  sudo iptables -I DOCKER-USER -p tcp -m conntrack --ctdir ORIGINAL \
    --ctorigdst 10.0.0.5 --ctorigdstport 3306 -j DROP
  sudo iptables -I DOCKER-USER -p tcp -s 10.0.0.6 -m conntrack --ctdir ORIGINAL \
    --ctorigdst 10.0.0.5 --ctorigdstport 3306 -j RETURN
  ```

  `--ctdir ORIGINAL` is required: without it the `DROP` also matches
  MariaDB's replies to the replica. `iptables` rules are lost on reboot;
  re-apply them from a systemd unit ordered `After=docker.service`. Check
  from a machine that is not a replica that 3306 does not answer.
- The first-login password change is enforced by
  `app/middleware/force_password_change.py`. Admins with
  `force_password_change=1` are redirected to `/change-password`.

## 8. Troubleshooting

| Symptom | First check | Doc |
|---|---|---|
| `db` reports `starting` for > 30 s | `docker compose logs db` for `permission denied` on volume mount; check `db_data` volume | — |
| `backend` reports `unhealthy` after start | `docker compose logs backend`; check `SECRET_KEY` is set and ≥ 32 chars | [`docs/security-coverage.md`](security-coverage.md#a04-auth) |
| `backend` restarts every ~2 s on first deploy with `Duplicate column` in logs | `database/init.sql` seeded the schema but left `alembic_version` empty; run `docker exec radius-backend alembic stamp head` (or rely on the auto-stamp in the backend startup hook, fixed in #75) | [`docs/deployment.md` → §6.5](#65-upgrades) |
| Active Sessions or the access log stop updating while RADIUS answers | Records are waiting in the SQL write queue: check the backlog (§6.3) and `docker compose logs radius` for `rlm_sql` errors; they drain once the database answers | [§6.3](#63-sql-write-queue-store-and-forward) |
| `radius` exits immediately | `docker compose logs radius`; usually a TLS or rlm_sql config; check `radius/certs/` is populated | [`docs/architecture.md` → data flow](architecture.md#22-nac--radius-authentication) |
| Login returns 401 with correct creds | Check `app_audit_log` for the failure reason; verify `SECRET_KEY` did not change mid-session | [`docs/security-coverage.md`](security-coverage.md#a04-auth) |
| Live log viewer shows nothing | Backend cannot reach Docker daemon (volume mount issue); verify `/var/run/docker.sock` is the host socket | [`docs/04-live-log-viewer.md`](04-live-log-viewer.md#architecture) |
| A NAS gets no reply (`unknown client` in the radius log) | The packet's source IP must match a `nas` row (exact IP, or a CIDR row containing it) and fall inside `RADIUS_DYNAMIC_CLIENT_NETWORK`. Hostname `nasname` rows are not matched. Secret changes take up to `RADIUS_CLIENT_LIFETIME` seconds | [`docs/01-nas-provisioning.md`](01-nas-provisioning.md) |
| `radtest` returns no reply | `docker compose ps` for radius; `docker compose logs radius` for "Ready to process requests" | [`docs/simulation/01-basic-access-request.md`](simulation/01-basic-access-request.md) |
| Syslog forwarded but no rows in `syslog_events` | Compare `SYSLOG_API_KEY` between `.env` and the running container; if they diverged after a `.env` edit, recreate the syslog container | [`docs/deployment.md` → rotating secrets](#6-rotating-secrets) |
| `pytest` reports `database is locked` | You're running backend-fast and a previous run aborted; SQLite file lock left behind | [`docs/testing.md`](testing.md#troubleshooting) |
| First `start.sh up -d --wait` on a new HA node ends with `radius-server` unhealthy | On a fresh `db_data` volume MariaDB first runs a temporary init server; FreeRADIUS can start against it, lose the connection and keep restarting. Run `./scripts/start.sh up -d` again once `radius-db` has finished initialising | [§6.7](#67-ha-primary-and-replica-nodes) |
| A new node cannot reach part of the network after Docker starts | Docker's default address pools (`172.17.0.0/16` and up) overlap a route of the site. Set `bip` and `default-address-pools` in `/etc/docker/daemon.json` to an unused range, the same on every node, then restart Docker | — |
| FreeRADIUS config check fails on Linux | `docker compose -f docker-compose.yml -f docker-compose.linux.yml config` to validate the override parses | — |

## 9. Where to look next

- **HA failover and replicas:** [`docs/ha-runbook.md`](ha-runbook.md)
- **Testing the deployment:** [`docs/testing.md`](testing.md)
- **Database migrations:** [`docs/database.md`](database.md#alembic-migration-history)
- **Architecture detail:** [`docs/architecture.md`](architecture.md)
- **Security threat model:** [`docs/security-coverage.md`](security-coverage.md)
