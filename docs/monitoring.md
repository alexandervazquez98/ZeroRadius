# Monitoring (Prometheus, Alertmanager, Grafana)

ZeroRadius ships a self-contained monitoring stack in `monitoring/`. Run it on a
machine that is **not** a ZeroRadius node, so it can still alert when the primary
is down. It scrapes every node and the primary panel, sends email alerts through
your SMTP server and provides Grafana dashboards.

## What is monitored

| Source | Scraped from | Series |
|---|---|---|
| Primary panel | `https://<panel>/api/metrics` (bearer token) | `zr_node_heartbeat_age_seconds`, `zr_node_replication_lag_seconds`, `zr_node_queue_backlog`, `zr_node_status_server_up`, `zr_backup_last_success_timestamp_seconds`, `zr_backup_last_run_ok`, `zr_backup_recorded`, and the [NetDevOps series](netdevops/orchestration-observability.md#3-metrics-and-dashboards) of the enabled modules |
| `mysqld-exporter` on each node | `<node>:9104` | `mysql_up`, `mysql_global_status_threads_connected`, `mysql_slave_status_*` |
| `radius-exporter` on each node | `<node>:9812` | `freeradius_total_access_requests`, `freeradius_total_access_accepts`, `freeradius_total_access_rejects` |

## Set up the monitoring host

1. Copy the settings and edit them:

   ```bash
   cd monitoring
   cp env.example .env
   ```

2. Create the targets files from the examples and list your nodes. Each entry needs
   the label `node` (the node's `NODE_NAME`). Files in `monitoring/targets/` are
   re-read by Prometheus without a restart.

   ```bash
   cp targets/panel.example.yml targets/panel.yml     # primary panel, through its stable name
   cp targets/mysqld.example.yml targets/mysqld.yml   # one entry per node, port 9104
   cp targets/radius.example.yml targets/radius.yml   # one entry per node, port 9812
   ```

3. Store the panel metrics token (the primary's `METRICS_TOKEN`) in a file. It is
   mounted read-only into Prometheus and never committed (`monitoring/secrets/` is ignored):

   ```bash
   mkdir -p secrets && printf '%s' "<METRICS_TOKEN>" > secrets/panel_token
   ```

4. Start it: `docker compose up -d`. Grafana is at `GRAFANA_ROOT_URL`
   (user `GRAFANA_ADMIN_USER`); the datasource and the four dashboards
   (ZeroRadius overview, RADIUS, Database, NetDevOps) are provisioned automatically. Use the
   `Node` variable at the top of each dashboard to filter nodes.

Prometheus (`:9090`) and Alertmanager (`:9093`) listen on `127.0.0.1` only; reach
them with an SSH tunnel or change the bind address.

### Settings (`monitoring/.env`)

| Variable | Default | Meaning |
|---|---|---|
| `PROMETHEUS_BIND_ADDRESS` / `PROMETHEUS_PORT` | `127.0.0.1` / `9090` | Where the Prometheus UI is published |
| `ALERTMANAGER_BIND_ADDRESS` / `ALERTMANAGER_PORT` | `127.0.0.1` / `9093` | Where the Alertmanager UI is published |
| `GRAFANA_BIND_ADDRESS` / `GRAFANA_PORT` | `127.0.0.1` / `3000` | Where Grafana is published (use `0.0.0.0` or a LAN address for remote access) |
| `GRAFANA_ROOT_URL` | `http://localhost:3000` | Public URL of Grafana (links in the UI) |
| `GRAFANA_ADMIN_USER` / `GRAFANA_ADMIN_PASSWORD` | `admin` / none | Grafana admin login; the stack refuses to start until the password is set |
| `PROMETHEUS_RETENTION` | `30d` | How long metrics are kept |
| `PANEL_TLS_INSECURE_SKIP_VERIFY` | `true` | `true` skips verification of the panel certificate (self-signed); set `false` when it is trusted |
| `SMTP_SMARTHOST` | | SMTP server as `host:port` |
| `SMTP_FROM` / `SMTP_TO` | | Sender and recipient (comma-separated list allowed) |
| `SMTP_AUTH_USERNAME` / `SMTP_AUTH_PASSWORD` | empty | SMTP login; leave empty for an open relay |
| `SMTP_REQUIRE_TLS` | `true` | Require STARTTLS (`false` only for a local catcher) |

Alertmanager's config is rendered from these variables when the container starts
(`monitoring/alertmanager/entrypoint.sh`); the password is written to a
container-local file, not into the config. After editing `.env`, run
`docker compose up -d` to recreate the containers.

## Node side (summary)

On every node (primary and replicas), set in the node's `.env` and start the optional profile:

- `METRICS_BIND_ADDRESS`: the address the exporters publish on (default `127.0.0.1`); set the address the monitoring host reaches.
- `METRICS_DB_PASSWORD` (and optionally `METRICS_DB_USER`, default `zr_metrics`): the read-only monitoring database account. Create it once, on the primary, after setting the password and restarting the stack: `./scripts/monitoring/create-exporter-user.sh` (it replicates to the replicas; the script refuses on a replica).
- `RADIUS_STATUS_SECRET`: the radius exporter reads Status-Server ([deployment.md](deployment.md) §6.1). With the Linux variant (`docker-compose.linux.yml`, host network) the default `RADIUS_STATUS_CLIENT_NETWORK=127.0.0.1/32` works. With the bridge variant the exporter queries from its container address: set `RADIUS_STATUS_CLIENT_NETWORK` to the compose network (e.g. `172.16.0.0/12`).
- `./scripts/start.sh --profile metrics up -d` starts `mysqld-exporter` (9104) and `radius-exporter` (9812) next to the usual services.

On the **primary** also set `METRICS_TOKEN`; the panel then serves `/api/metrics`
(with it unset the endpoint is disabled and returns 404).

## Firewall

Allow the exporter ports (9104, 9812) **only from the monitoring host**, and the
panel HTTPS port from it as well. Do not expose the exporters publicly; they have
no authentication.

## Alerts

| Alert | Fires when | What to do |
|---|---|---|
| `NodeDown` (critical) | A node's heartbeat is older than 180 s, or the primary panel cannot be scraped, for 2 min | Check the node and its stack; if the primary is lost see [docs/ha-runbook.md](ha-runbook.md) (promote a replica) |
| `MultiplePrimaries` (critical) | More than one node with a fresh heartbeat reports the primary role, for 1 min | A demoted primary is back and writable: stop it and rejoin it as a replica, see [docs/ha-runbook.md](ha-runbook.md) "Bring the old primary back" |
| `ReplicationLagHigh` (warning) | Replica lag over 60 s for 5 min | Check network and load on the replica; see [docs/ha-runbook.md](ha-runbook.md) |
| `QueueGrowing` (warning) | Detail queue backlog over 100 for 10 min | The replica cannot forward details to the primary; check connectivity and the primary; see [docs/ha-runbook.md](ha-runbook.md) |
| `BackupFailed` (critical) | Last backup run failed, no full backup in 26 h, or none recorded | See [docs/backup-runbook.md](backup-runbook.md) |
| `MySQLDown` (critical) | `mysql_up == 0` for 2 min | Check the `db` container and the exporter account (`METRICS_DB_PASSWORD`) |
| `PanelMetricsDown` (warning) | Prometheus cannot scrape `/api/metrics` for 2 min | Check the panel, `METRICS_TOKEN`, `secrets/panel_token` and the panel target name; suppressed while `NodeDown` fires for the same node |
| `DeviceBackupStale` (warning) | A NAS with backups on has had no successful backup for 24 h, or never had one, for 15 min | See **Config Backup** for the error; one alert per device ([netdevops/orchestration-observability.md](netdevops/orchestration-observability.md)) |
| `CredentialRotationFailed` (warning) | The local account or RADIUS secret rotation of a NAS failed, is incomplete or is stuck | See [netdevops/credential-rotation.md](netdevops/credential-rotation.md) section 3 |
| `DeviceNotCompliant` (warning) | The last backup of a NAS breaks a rule of its category without an accepted exception | See **Compliance**; one alert per device ([netdevops/compliance.md](netdevops/compliance.md)) |
| `NetDevOpsMetricsFailed` (warning) | The panel could not read a NetDevOps section for 5 min, so its alerts cannot fire | Check the backend log of the primary |

Emails are grouped by alert name and node, repeated every 4 h while firing, and a
resolved email is sent when the problem clears.

While the primary's panel cannot be scraped, the alerts built on its
`zr_*` series (backup, replication lag, queue, other nodes' heartbeats) have no
data and are reported as resolved; `NodeDown` for the primary covers that
time. Check them again once the panel is back.

## Test an alert

1. Open `http://127.0.0.1:9090/alerts` (Prometheus) to see rule states.
2. Send a synthetic alert to check SMTP delivery:

   ```bash
   docker compose exec alertmanager amtool alert add TestAlert node=test \
     --annotation=summary="Test alert" --alertmanager.url=http://localhost:9093
   ```

3. For a real trigger, stop a node's `radius-exporter`/heartbeat or `docker stop`
   the node's `db` and wait for the `for:` duration of the matching rule.
4. Validate edits to the rules with `promtool check rules monitoring/prometheus/rules/zeroradius.yml`.
