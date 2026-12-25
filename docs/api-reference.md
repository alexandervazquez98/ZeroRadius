---
goal: Provide a complete, navigable index of every REST endpoint exposed at the FastAPI root (no `/api/v1` prefix — the backend mounts routes directly under `/`), so an AI agent can locate the right route without re-reading the source.
audience: agent
prerequisites:
  - Stack running and JWT obtainable (see [`docs/00-agent-quickstart.md`](00-agent-quickstart.md))
  - Understanding of role hierarchy (`superadmin > admin > auditor`)
inputs:
  - JWT (required for everything except `/auth/token`)
outputs:
  - HTTP response per the route's documented schema
---

# API Reference

> **Conventions:**
> - All routes live under `/` unless noted otherwise.
> - All writes are rate-limited (see [`docs/modules/rate-limiting.md`](modules/rate-limiting.md)).
> - All mutations emit an entry in `app_audit_log` with the module's
>   `EventCode.ADMIN_*` constant.

## 0. Authentication

| Method | Path | Roles | Notes |
|---|---|---|---|
| `POST` | `/auth/token` | none | Form-encoded (`username`, `password`) → JWT |
| `POST` | `/auth/refresh` | valid token | Returns a new JWT for the same session (`auth_time` kept), expiring after the idle period (`ACCESS_TOKEN_EXPIRE_MINUTES`) but never after `SESSION_MAX_HOURS` from sign-in. Re-reads the admin: disabled or deleted → 401. Past the session lifetime, or a token without `auth_time` → 401 `"Session expired. Please sign in again."`. Rate limit `30/minute` |
| `POST` | `/auth/change-password` | active user | Body: `{"current_password", "new_password"}` |
| `GET` | `/users` | active | List RADIUS user check attributes (`radcheck`). Password values are never returned: password rows have `value: null` and `has_password: true`. `ai_assistant` marks the rows of [AI assistants](modules/radius-users.md#4-ai-assistants-395) (#395) |
| `POST` | `/users/check` | `admin` / `superadmin` / `helpdesk` | Create a RADIUS user attribute row. `readonly` and `auditor` get 403 |
| `POST` | `/users/reply` | `admin` / `superadmin` / `helpdesk` | Add a reply attribute (privileges, e.g. `Motorola-Cambium-Canopy-UserLevel`). `readonly` and `auditor` get 403 |
| `DELETE` | `/users/reply/{id}` | `admin` / `superadmin` / `helpdesk` | Remove a reply attribute. `readonly` and `auditor` get 403 |
| `PUT` | `/users/check/{id}` | `admin` / `superadmin` | Omit `value` to keep the current password; changing a password attribute requires a new `value` (422 otherwise); a password `value` is accepted only for `Cleartext-Password` / `MD5-Password` / `NT-Password` (422 for `Crypt-Password`, `SSHA-Password`, …). The UI changes passwords only through reset-password. Renaming the user moves its access policies (`moved_policies` in the answer); `409` when the new name is another user or already has policies. The AI assistant mark moves with the user; `409` when the new name is a service account |
| `DELETE` | `/users/check/{id}` | `admin` / `superadmin` | Delete a row. With the last row of the user its access policies are deleted too: `{ok, deleted_policies}` |
| `POST` | `/users/check/{id}/reset-password` | `admin` / `superadmin` | Body: `{"password": "..."}` or `{"generate": true}`, optional `password_type` (`Cleartext-Password` / `MD5-Password` / `NT-Password`, default: current). Returns `generated_password` only when generated (shown once): 16 characters (letters, digits, `-`, `_`), the most some devices accept (#295). Audited as `PASSWORD_RESET` without the value. Revokes a pending setup link |
| `POST` | `/users/check/{id}/setup-link` | `admin` / `superadmin` | Body: optional `password_type` (default: current). Returns a one-time `token` (shown once; the UI builds `<origin>/setup-password/<token>`) valid 72 h. **Blocks the current password immediately**; revokes a previous pending link. `GET /users` shows `setup_link.status` (`pending` / `expired` / `used` / `revoked`), `created_by`, `expires_at`. Audited as `PASSWORD_SETUP_LINK_CREATED` |
| `GET` | `/password-setup/{token}` | none (token) | `{"username", "expires_at"}` while valid; 404 unknown token, 410 used / expired / replaced |
| `POST` | `/password-setup/{token}` | none (token) | Body: `{"password"}`. Sets the password with the type chosen by the admin and consumes the link (single use, atomic). Audited as `PASSWORD_SETUP_LINK_USED` |
| `GET` | `/` | none | Welcome message |
| `GET` | `/health` | none | `{"status": "ok", "version": "X.Y.Z", "services": {...}}` (database and dependency checks; `version` is the running code, read by `scripts/deploy/deploy.sh`, #250); used by the container healthcheck |
| `GET` | `/system/ntp-status` | `admin` / `superadmin` | Clock offset measured with one SNTP request to `NTP_SERVER`: `synchronized`, `offset_ms`, `stratum`, `reference_server`, `last_sync`, `alert` (offset > 500 ms or no valid reply), `configured` (`false` when `NTP_SERVER` is unset; then `alert` is `false`). Cached 60 s |
| `GET` | `/system/backup-status` | `admin` / `superadmin` | Last backup runs (#157): `full` and `binlogs` (`ok`, `last_attempt`, `last_success`, `file`, `error`, or `null` when never run; `full` also has `started_at`, `finished_at`, `duration_seconds` and `size_bytes` (#197), `null` for runs recorded before them and `size_bytes` `null` for a failed run), `alert` and `reasons` (no backup recorded, a failed run, last full older than `BACKUP_MAX_AGE_HOURS`, binlogs older than `BACKUP_BINLOG_MAX_AGE_MINUTES`), `running` while a full backup runs (#194: `started_at`, `percent`, `eta_seconds`, the last two `null` while unknown), `null` otherwise, and `next_full_at`, the next scheduled full backup from `BACKUP_TIME` (#199; `null` when the setting is invalid). See [backup-runbook.md](backup-runbook.md) |
| `GET` | `/system/server-files` | `admin` / `superadmin` | Encrypted copy of the server files (#335): `alert`, `reasons`, `key` (`fingerprint`, `created_at`, `created_by`, or `null`), `last_copy` made with that key (`created_at`, `size_bytes`, or `null`) and `last_check`, the last time the files were checked for changes. Never the copy. See [backup-runbook.md](backup-runbook.md#server-files) |
| `POST` | `/system/server-files/recovery-key` | `superadmin` | Creates the recovery key. Body `{"password"}` (your own); `201` with `recovery_key` and `fingerprint`. The key is returned **only here**: the server keeps the half that encrypts. Later copies need the new key. `403` wrong password. Audit action `recovery_key_create`. Rate limit `5/minute` |
| `GET` | `/notifications` | `admin` / `superadmin` | Global notifications (#197), newest first: `{"items": [...], "total"}`; each item `id`, `created_at`, `level` (`info` / `warning` / `error`), `source` (`backup`, `config_backup`, `change_control`, `service_login`), `title`, `message`, `acked_at`, `acked_by` (UTC ISO strings with `Z`). Query: `unread=true` (only unacknowledged), `skip` (default 0), `limit` (default 20, max 100) |
| `GET` | `/notifications/unread-count` | `admin` / `superadmin` | `{"unread": n}`: notifications nobody acknowledged yet |
| `POST` | `/notifications/{id}/ack` | `admin` / `superadmin` | Marks one notification read **for every admin** and returns it with `acked_by` and `acked_at`; the first acknowledgement is kept. `404` if unknown |
| `POST` | `/notifications/ack-all` | `admin` / `superadmin` | Marks every unread notification read for every admin: `{"acked": n}` |
| `GET` | `/modules` | active | Optional modules (#264), in display order: each `key` (`device_access` / `config_backup` / `credential_rotation` / `change_control` / `compliance`), `name`, `description`, `enabled`. Every module is disabled until a superadmin enables it. Rate limit `120/minute` |
| `PUT` | `/modules/{key}` | `superadmin` | Enables or disables a module. Body `{"enabled": true\|false}`; returns the module. `404` unknown key. Audit action `module_enable` / `module_disable` (table `modules`, `target_user` = key, `old_value` / `new_value` = `{"enabled"}`). While a module is disabled its routes answer `404` and its background jobs do not run; they run only on the primary. Rate limit `30/minute` |
| `GET` | `/device-access/credential-profiles` | `admin` / `superadmin` | Device access module (#265; every `/device-access` route answers `404` while the module is disabled and `503` `Vault key not configured: ...` while `ZR_VAULT_KEY` is missing or invalid). Profiles by name: `id`, `name`, `description`, `username`, `source` (`vault` or `radius`), `has_password` (`false` for `radius`), `has_enable_secret`, `nas_count`, `updated_at`, `updated_by`. Never returns a password or enable secret |
| `GET` | `/device-access/service-accounts` | `superadmin` | RADIUS users in the group `zr-service-accounts`, to choose from in a profile: `[{username, problem, has_policy}]`; `problem` is why it cannot be used, or `null`; `has_policy` is whether it has an active access policy. Never a password |
| `POST` | `/device-access/credential-profiles` | `superadmin` | Body `{name, description?, username, source?, password?, enable_secret?}` (`password` is required unless `source` is `radius`); stored encrypted. `source: "radius"` takes the password from that RADIUS user and refuses `password`; the user must be in the group `zr-service-accounts` with one `Cleartext-Password` (`422` with the reason otherwise). `201` with the profile; `409` duplicate name; `422` missing or too long field (the rejected value is not echoed). Audit `credential_profile_create` (`new_value.fields`, no secrets) |
| `PUT` | `/device-access/credential-profiles/{id}` | `superadmin` | Any of `name`, `description`, `username`, `source`, `password`, `enable_secret`. Changing `source` to `vault` requires `password`; a `radius` profile is checked again on every change. An omitted secret is kept; `enable_secret: ""` clears it. Audit `credential_profile_update` (fields changed) |
| `DELETE` | `/device-access/credential-profiles/{id}` | `superadmin` | `204`; `409` while assigned to a NAS. Audit `credential_profile_delete` |
| `GET` | `/device-access/nas` | `admin` / `superadmin` | Every NAS with its management data: `{items, total}`; each `nas_id`, `nasname`, `shortname`, `category_id`, `category_name`, `managed`, `vendor`, `model`, `mgmt_ip`, `effective_mgmt_ip` (`nasname` when `mgmt_ip` is null and `nasname` is one address), `protocol`, `port`, `effective_port` (22 SSH / 23 Telnet when null), `credential_profile_id`, `credential_profile_name`, `backup_enabled`, `automation_supported` (the automation engine supports the model; null while unmanaged), `updated_at`, `updated_by`; plus `automation_platforms`, the supported models. Query `category_id`, `q` (up to 128 characters: case-insensitive partial match on NAS name, address, category, management IP, vendor, model, protocol, port and credential profile name; `yes` or `no` also match the backup flag; never a credential), `skip`, `limit` (default 50, max 200) |
| `PUT` | `/device-access/nas/{nas_id}` | `admin` / `superadmin` | Body `{vendor, model, mgmt_ip?, protocol: ssh\|telnet\|https (`https` only for `cambiumepmp`), port?, credential_profile_id?, backup_enabled}`; creates or replaces the management data (the NAS is not changed); `model` is saved in lowercase. `404` unknown NAS, `422` unknown profile or invalid field. Audit `nas_management_update` (old and new) |
| `DELETE` | `/device-access/nas/{nas_id}` | `admin` / `superadmin` | Removes the management data only. `204`; `404` when it has none. Audit `nas_management_delete` |
| `POST` | `/device-access/nas/bulk` | `admin` / `superadmin` | Body `{category_id or nas_ids, vendor?, model?, protocol?, port?, credential_profile_id?, backup_enabled?}`: applies the given fields to every NAS of the category, or to the NAS in `nas_ids` (1-5000); exactly one of the two, `422` otherwise or with an unknown NAS; `{created, updated, warnings}` (`warnings`: a model the automation engine does not support; it is still applied). `422` when NAS without data would be created without `vendor` and `model`. Rate limit `10/minute` |
| `POST` | `/device-access/nas/bulk/csv` | `admin` / `superadmin` | Multipart `file`, query `dry_run`. Columns `nasname, vendor, model, mgmt_ip, protocol, port, credential_profile, backup_enabled` (`yes`/`no`); same file rules as `POST /nas/bulk/csv`. `{created, updated, errors: [{row, nasname, error}], warnings: [{row, nasname, warning}], dry_run}`; rows with a warning are applied. Rate limit `10/minute` |
| `GET` | `/device-access/nas/bulk/template` | `admin` / `superadmin` | CSV template |
| `GET` | `/config-backup/status` | `admin` / `superadmin` / `auditor` | Config backup module (#266; `404` while it is disabled). NAS with Backup on and their last Oxidized run: `nas_id`, `nasname`, `shortname`, `category_name`, `has_credentials`, `last_attempt_at`, `last_success_at`, `last_status` (`ok`/`failed`/`null`), `last_error`, `last_commit`, `last_commit_at` (UTC; `null` for commits stored before #342), `is_new` (nobody has acknowledged or read the last commit), `stale` (no success in 24 h), `backup_requested_at` (UTC; a backup asked for from the panel that has no result yet, else `null`). Query `category_id`, `stale`, `skip`, `limit` (max 200). Also `total`, `stale_count`, `stale_after_hours`, `service` (`running`/`stopped`/`missing`/`unknown`). Query `q` (up to 128 characters) searches name, address, category, status, error and commit, and for `admin` / `superadmin` also the management data |
| `POST` | `/config-backup/nas/{nas_id}/backup` | `admin` / `superadmin` | Ask Oxidized to back up one NAS next (#357). `202` `{requested_at}`: it is only queued; `backup_requested_at` of the status is `null` again when the result arrives. `409` `Backup is off for this NAS`, `This NAS has no credential profile` or `Oxidized has not loaded this NAS yet. Try again in a minute`; `503` `Oxidized is not running` or `Oxidized does not answer`; `404` `NAS has no configuration backups`. Audited as `config_backup_request` |
| `POST` | `/config-backup/nas/{nas_id}/ack` | `admin` / `superadmin` / `auditor` | Acknowledge the new configuration of one NAS for everyone (#342). Body `{commit}`: the `last_commit` shown. `204`, also when it was already acknowledged (the first one is kept); `409` `A newer configuration was stored`; `404` `NAS has no configuration backups`. Audited as `config_ack`. Viewing, comparing or downloading that commit acknowledges it too |
| `GET` | `/config-backup/nas/{nas_id}/versions` | `admin` / `superadmin` / `auditor` | Config history (#269): stored configurations of one NAS, newest first: `{nas_id, nasname, shortname, versions: [{oid, date, changes: [{received_at, message}], authors: [{type, name}]}]}`. `authors` (#359): `type` is `automatic`, `ai` (an AI assistant, #395), `user`, `local` or `unknown`; `name` is set only for `user` and `ai`. Stored with the change while Change control is on, otherwise worked out at read time. `changes` are the configuration-change syslog messages received after the previous version and up to this one. Query `limit` (default 50, max 200). `404` `NAS has no configuration backups`; `503` `Oxidized is not running` |
| `GET` | `/config-backup/nas/{nas_id}/diff?from=<oid>&to=<oid>` | `admin` / `superadmin` / `auditor` | Side-by-side diff of two versions: `{from: {oid, date}, to: {oid, date}, added, removed, rows: [{type, left_no, left, right_no, right, count}]}`; `type` is `equal`, `delete`, `insert`, `replace` or `skip` (`count` unchanged lines folded). `from` and `to` are full 40-character commit ids; `422` otherwise; `404` `Version not found`. Query `full=true` keeps the unchanged lines (no `skip` rows) and is audited as `config_view` |
| `GET` | `/config-backup/nas/{nas_id}/versions/{oid}` | `admin` / `superadmin` / `auditor` | One version to show in the panel (#318): `{oid, date, content}`, secrets already removed. Same errors as the diff; `503` `Oxidized is not running`. Audited as `config_view` |
| `GET` | `/config-backup/nas/{nas_id}/versions/{oid}/download` | `admin` / `superadmin` / `auditor` | One version as a `text/plain` attachment `<shortname>-<YYYYmmdd-HHMMSS>-<commit8>.cfg`, secrets already removed. Audited as `config_download` |
| `GET` | `/config-backup/nas/{nas_id}/originals` | `admin` / `superadmin` | Encrypted original configurations of one NAS (#370), newest first: `{supported, items: [{id, size_bytes, stored_at, last_seen_at}]}` (UTC). `supported`: its Oxidized model sends them. Never the content. `404` `NAS has no configuration backups` |
| `POST` | `/config-backup/nas/{nas_id}/originals/{original_id}/download` | `admin` / `superadmin` | One original as the device exported it, **with its secrets**. Body `{reason}` (required, up to 500 characters). `application/octet-stream` attachment `<shortname>-<YYYYmmdd-HHMMSS>-original.<ext>`. `404` `Version not found`; `503` when the vault key is missing or is not the one that encrypted it. Audited as `config_original_download` with the reason |
| `GET` | `/changes` | `admin` / `superadmin` / `auditor` | Change control module (#272; `404` while it is disabled). Change records, latest window first: `{items: [{id, type, reason, ticket, window_start, window_end, created_by, created_at, cancelled_by, cancelled_at, late, devices: [{nas_id, nas_name, before, after}], commit_count}], total}`. `before` and `after` are the checkpoints of the NAS (#357): `null` when never taken, or `{state, requested_by, requested_at, finished_at, commit, error, late}` with `state` `pending`, `ok` or `failed`. Dates are UTC; `nas_id` is `null` once the NAS is deleted. Query `q` (reason, ticket, type, author, NAS name), `nas_id`, `active` (`false`: only cancelled), `skip`, `limit` (max 200) |
| `POST` | `/changes` | `admin` / `superadmin` | Create a record: `{type, nas_ids, reason, ticket?, window_start, window_end}`; `type` is `standard`, `normal` or `emergency`; a date without offset is UTC. `201`; `422` `Only an emergency change can be recorded after it started` (more than 5 minutes) or `Unknown NAS`. Audited as `change_create` |
| `POST` | `/changes/{change_id}/cancel` | `admin` / `superadmin` | Cancel a record; its commits go to another record that covers them or become unregistered. `409` when it is already cancelled. Audited as `change_cancel` |
| `POST` | `/changes/{change_id}/checkpoints` | `admin` / `superadmin` | Back up the NAS of a record now and keep the version each one has (#357): `{phase, nas_ids?}`; `phase` is `before` or `after`; without `nas_ids`, every NAS whose checkpoint is missing or failed. `202` with the record: the result arrives later. A NAS that cannot be backed up gets a `failed` checkpoint with the reason. `409` `The change record is cancelled` or `The checkpoint before the change is already taken`; `422` `The change record does not include this NAS`; `503` `Oxidized is not running`. Audited as `change_checkpoint` |
| `GET` | `/changes/report` | `admin` / `superadmin` / `auditor` | Weekly share of configuration changes with a record, current week first: `{target_percent, weeks: [{week_start, total, registered, percent}]}`. Weeks start on Monday 00:00 UTC; `percent` is `null` without changes. Query `weeks` (default 12, max 52) |
| `GET` | `/changes/commits` | `admin` / `superadmin` / `auditor` | Configuration changes stored while the module is on, newest first: `{items: [{id, nas_id, nas_name, commit, committed_at, first_change_at, last_change_at, time_source, change_id, linked_by, authors}], total}`. `authors` (#359): `[{type, name}]` as in the config history, or `null` for changes stored before it was recorded. `change_id` `null`: unregistered; `linked_by` `null`: linked automatically. Query `registered`, `change_id`, `author` (`automatic`, `user` or `ai`: at least one author of that type), `skip`, `limit` (max 200) |
| `POST` | `/changes/commits/{commit_id}/link` | `admin` / `superadmin` | Link a commit by hand: `{change_id}`. `422` `The change record does not include this NAS`; `409` `The change record is cancelled`. Audited as `change_link` |
| `POST` | `/automation/runs` | `superadmin` | Automation engine (#274; Credential rotation module, `404` while it is disabled). Queue a playbook: `{playbook, nas_ids (1-100), purpose}`; returns the run (`201`, state `pending`). Only `zr_show_version` exists. `409` `Automation runs only on the primary node` on a replica (nothing recorded); `422` `Unknown playbook`, `Unknown NAS` or `NAS without management data or credentials`. Audited as `automation_run_request` |
| `GET` | `/automation/runs` | `admin` / `superadmin` / `auditor` | Runs, newest first: `{total, items: [{id, run_uuid, playbook, purpose, requested_by, state, target_nas_ids, target_names, host_results, error, created_at, started_at, finished_at}]}`. `state` is `pending`, `running`, `successful`, `failed`, `timeout` or `error`; `host_results` is `[{nas_id, name, status, msg}]` with `status` `ok`, `changed`, `failed`, `unreachable` or `skipped`; `target_names` has the device names in the order of `target_nas_ids`. Query `skip`, `limit`, `q` (device name or address, playbook, purpose, requester, state, or `#<id>`) |
| `GET` | `/automation/runs/{id}` | `admin` / `superadmin` / `auditor` | One run with its Ansible `output` (secrets masked, at most 64 KiB). `404` `Run not found` |
| `GET` | `/credential-rotation/accounts` | `admin` / `superadmin` / `helpdesk` / `auditor` | Device local account rotation (#270; Credential rotation module, `404` while it is disabled). State per NAS, never secrets. Full contract: [credential-rotation.md](netdevops/credential-rotation.md#11-api) |
| `POST` | `/credential-rotation/nas/{nas_id}/reveal` | `admin` / `superadmin` / `helpdesk` | Current local username and password (`no-store`). Audited as `local_credential_reveal`; the first view schedules a rotation 8 h later. `409` on a replica |
| `POST` | `/credential-rotation/jobs` | `superadmin` | Dry run for `scope` `all` / `category` / `nas`; `target` `local_account` (default) or `radius_secret` (#271). `409` on a replica |
| `GET` | `/credential-rotation/jobs`, `/credential-rotation/jobs/{id}` | `admin` / `superadmin` / `helpdesk` / `auditor` | Dry run, rotation and automatic jobs with the result per NAS |
| `POST` | `/credential-rotation/jobs/{id}/confirm` | `superadmin` | Rotate the NAS that passed a finished dry run (once) |
| `GET` | `/credential-rotation/radius-secrets` | `admin` / `superadmin` / `helpdesk` / `auditor` | RADIUS shared secret rotation (#271): eligibility, reason and state per NAS, never secrets |
| `POST` | `/credential-rotation/radius-secrets/{nas_id}/reveal` | `superadmin` | Current, new and previous secret of a NAS in `manual` review (`no-store`, audited as `radius_secret_reveal`). `409` otherwise or on a replica |
| `POST` | `/credential-rotation/radius-secrets/{nas_id}/resolve` | `superadmin` | Close a manual review and delete the stored copies (`radius_secret_resolve`). Body: `{"outcome": "new" \| "previous"}`, the secret the device ended with; sets the state to `done` or `reverted`. `422` without a valid outcome, `409` when not in manual review or on a replica |
| `GET` | `/nodes` | `admin` / `superadmin` | HA nodes (#158), read-only: `nodes` (one per node that sent a heartbeat, primary first then by name: `node_name`, `node_role`, `status` `green` / `yellow` / `red`, `reasons`, `sent_at`, `received_at`, `first_seen_at` as UTC ISO strings with `Z`, `replication_lag_seconds`, `queue_backlog`, `status_server`, `version` (image version `X.Y.Z`, `null` for nodes that predate this field), `update_report` (last report of the node's update agent, #252: `{order_id, state}` with `state` `claim` / `succeeded` / `rolled_back` / `failed`, or `null` when it sent none), `backup` (backups the node takes itself, #335: `alert`, `reasons`, `last_full_at`, `last_full_size_bytes`, `last_binlog_at`, `free_bytes`, or `null` when it takes none; it never changes `status`), `update` (replicas only, `null` on the primary; #251: `state` `up to date` / `update available` / `updating` / `updated` / `rolled back` / `failed` / `expired` / `cancelled` / `unknown`, `target_version`, `order_id`, `order_state`, `authorized_by`, `authorized_at`, `expires_at`, `offer` = `{version, tag, commit_sha}` or `null`, `blocked_reason` = the rule that stops an order, or `null`)) `thresholds` (`stale_seconds`, `lag_warn_seconds`, `backlog_warn`) and `primary_health` (`version`, `healthy_since`, `healthy_seconds`, `soak_seconds`: how long the primary has been green on its version). Red when no heartbeat for more than `NODE_STALE_SECONDS` (default 180); yellow when lag > `NODE_LAG_WARN_SECONDS` (60), backlog > `NODE_BACKLOG_WARN` (100), Status-Server `failed`, or a version different from the single live primary's (#249). Rate limit `60/minute` |
| `POST` | `/nodes/{node_name}/update-orders` | `superadmin` | Authorizes updating one replica to the primary's running release (#251). Body `{"password"}`: the caller's own password, `403` when wrong (no order is created). `201` with the order (`id`, `node_name`, `version`, `tag`, `commit_sha`, `authorized_by`, `authorized_at`, `expires_at`, `state` `pending`). `404` unknown node. `409` with a `detail` naming the rule when: the node is not a replica or has no fresh heartbeat, runs the primary's version already, the primary has not been healthy on its version for `UPDATE_SOAK_MINUTES` (default 60), no `deployments` row exists for the primary's version (deploy it with `scripts/deploy/deploy.sh`), an order is pending or running (one update at a time), or the last update of another node failed or rolled back. An order not started within `UPDATE_ORDER_TTL_MINUTES` (default 30) shows as `expired` and may be replaced. Audit action `update_order_authorize` (table `update_orders`; `new_value`: `order_id`, `node`, `version`, `tag`, `sha`). Rate limit `10/minute` |
| `POST` | `/nodes/update-orders/{order_id}/cancel` | `superadmin` | Cancels a pending order (#251). Body `{"password"}`; `403` when wrong, `404` unknown order, `409` when it is not pending (started, finished, cancelled or expired). Returns the order with `state` `cancelled`. Audit action `update_order_cancel`. Rate limit `10/minute` |
| `GET` | `/metrics` | `Authorization: Bearer <METRICS_TOKEN>` | Prometheus text format (#159), for the Prometheus on the monitoring host; not part of the admin panel session. Disabled (`404`) while `METRICS_TOKEN` is unset or empty; `401` for a missing or wrong token (constant-time comparison); not rate limited. Gauges: `zr_node_heartbeat_age_seconds{node,role}`, `zr_node_replication_lag_seconds{node}` (absent when unknown), `zr_node_queue_backlog{node}`, `zr_node_status_server_up{node}` (1 ok / 0 failed, absent when disabled), `zr_backup_last_success_timestamp_seconds{kind}` and `zr_backup_last_run_ok{kind}` (`kind` = `full` or `binlogs`, absent when never run), `zr_backup_recorded` (1 when a full backup result exists). On the primary, the enabled NetDevOps modules add the [NetDevOps series](netdevops/orchestration-observability.md#3-metrics-and-dashboards). Through the panel: `/api/metrics` |
| `GET` | `/system/health/containers` | `admin` / `superadmin` | Resource snapshot of the containers of this compose project only (label `com.docker.compose.project`; `COMPOSE_PROJECT_NAME` overrides detection; empty list if unknown). Cached 10 s |
| `GET` | `/system/health/resources` | `admin` / `superadmin` | Host resource snapshot |
| `WS` | `/system/logs/stream` | `admin` / `superadmin` | WebSocket: live FreeRADIUS stdout |
| `POST` | `/sessions/*` | active | Active session management |

> `POST /auth/token` is not rate-limited through the limiter (so lockout
> still applies). See [`docs/modules/admin-users.md`](modules/admin-users.md#4-forced-password-change).

## 1. Core CRUD by domain

For each domain, deep documentation lives under `docs/modules/<name>.md`.

| Domain | Module doc | Router paths |
|---|---|---|
| NAS / RADIUS clients | [`docs/01-nas-provisioning.md`](01-nas-provisioning.md) | `/nas` (CRUD), `/nas/bulk/csv`, `/nas/bulk/template` ; `/nas-categories` (CRUD) — see [`docs/modules/nas-categories.md`](modules/nas-categories.md) |
| Groups (RADIUS groups) | [`docs/modules/access-policies.md`](modules/access-policies.md) §5. `zr-service-accounts` and `zr-ai-assistants` are reserved marks: `POST /groups/assign` answers `409` for a user that holds the other one, and `zr-ai-assistants` takes no attributes (`422`) | `/groups/reply`, `/groups/check`, `/groups/policy`, `/groups/rename`, `/groups/usage` |
| Sessions | (no doc — see `routers/sessions.py`) | `/sessions` |
| Audit | [`docs/modules/audit.md`](modules/audit.md) | `/audit/admin`, `/audit/access`, `/audit/export` |
| Dictionaries | [`docs/modules/dictionaries.md`](modules/dictionaries.md) | `/dictionary/files`, `/upload`, `/rename`, `/content/{fn}`, `/builtin`, `/attributes`, `/values/{attr}`, `/radius-logs` |
| Admin users | [`docs/modules/admin-users.md`](modules/admin-users.md) | `/admin-users`, `/admin-users/{id}`, `/admin-users/{id}/unlock` |
| RADIUS user passwords | [`docs/modules/radius-users.md`](modules/radius-users.md) | `/users/check/{id}/reset-password`, `/users/check/{id}/setup-link`, `/password-setup/{token}` |
| Syslog | [`docs/modules/syslog-dashboard.md`](modules/syslog-dashboard.md) | `/syslog/ingest`, `/syslog`, `/syslog/nas-status` |
| Device restarts | [`docs/device-restarts.md`](device-restarts.md) | `/device-restarts`, `/device-restarts/report`, `/device-restarts/export` |
| Network Segments | [`docs/modules/network-segments.md`](modules/network-segments.md) | `/network-segments`, `/network-segments/{id}` |
| Access Policies | [`docs/modules/access-policies.md`](modules/access-policies.md) | `/access-policies/assignments` (CRUD + bulk + preview); `/access-policies/bandwidth-profiles` |
| Circuits (CIR) | [`docs/modules/circuits.md`](modules/circuits.md) | `/circuits`, `/circuits/resolve`, `/circuits/{id}` |
| Device Registry | [`docs/modules/device-registry.md`](modules/device-registry.md) | `/device-registry`, `/device-registry/{id}`, `/device-registry/bulk`, `/device-registry/bulk/csv`, `/device-registry/bulk/template`, `/device-registry/stats` |

### NAS list

| Method | Path | Roles | Notes |
|---|---|---|---|
| `GET` | `/nas` | any active user | Returns a JSON list of NAS ordered by `id`. Optional query: `limit` (1–100) and `offset` (≥ 0) for pages; `nasname`, `shortname`, `type`, `description` (case-insensitive partial match); `category_id` (> 0). Filters combine with AND. The `secret` is never filterable (a `secret=` parameter is ignored). Without `limit` the whole filtered list is returned. The `X-Total-Count` response header always holds the number of rows matching the filters, before `limit`/`offset` (exposed to browsers through CORS). Invalid values → 422. Rate limit 60/minute |
| `GET` | `/nas-categories` | any active user | Each category includes `nas_count`, the number of NAS assigned to it |

### NAS bulk import

| Method | Path | Roles | Notes |
|---|---|---|---|
| `POST` | `/nas/bulk/csv` | `admin` / `superadmin` | Multipart field `file` (UTF-8 CSV, BOM allowed, ≤ 1 MB → 413, ≤ 5000 data rows → 422). Columns `nasname, shortname, secret, category, type, description`, separated by `,` or `;` (decided by the header line); `nasname` and `secret` headers are required (422 otherwise). Query: `default_category_id` (used when a row's `category` is empty; 422 if unknown), `dry_run=true` (validate only, write nothing). Rows are validated like `POST /nas`, plus `secret` ≤ 60 chars and `category` must be an existing category name. A nasname matching one existing row updates it; matching several rows or repeating inside the file is a row error. Returns `{"created", "updated", "errors": [{"row", "nasname", "error"}], "dry_run"}` (`row` is the 1-based data row). Valid rows are committed together with one `BULK_CSV` audit entry (counts only, no secrets). Does not restart FreeRADIUS. Rate limit 10/minute |
| `GET` | `/nas/bulk/template` | `admin` / `superadmin` | CSV template with the header and two sample rows (documentation addresses, placeholder secrets) |

## 2. Endpoint shapes (request / response)

For request bodies and response schemas, consult the matching module doc.
All Pydantic schemas are in `backend/app/schemas/`.

## 3. Pagination conventions

- `limit`: defaults to 50, hard cap 100 on audit endpoints; cap 500 on
  `/syslog`.
- `offset`: zero-based; combine with `limit` to iterate.
- `response.model=list[T]`: a plain array (no envelope). `GET /syslog` is
  the exception — it returns `{ events, has_more, total, next_cursor,
  start_date, end_date, default_range_hours, max_range_hours,
  filtered_max_range_hours }`, takes `cursor` instead of `offset`, and only
  reads an 8-hour window, or up to 7 days with a full device IP or a
  `nas_name` matching at most 50 NAS (see `docs/modules/syslog-dashboard.md`).
- `GET /audit/export`: when JSON and ≥ 1000 results, the response is a
  streaming `Transfer-Encoding: chunked` JSON array.

## 4. Standard error shapes

| Status | Body | Cause |
|---|---|---|
| 400 | `{"detail": "..."}` | Pydantic validation, duplicate name, missing header |
| 401 | `{"detail": "Not authenticated"}` | Missing / invalid JWT |
| 403 | `{"detail": "..."}` | Role gate blocked the request; `force_password_change` pending |
| 404 | `{"detail": "..."}` | Entity not found |
| 409 | `{"detail": "..."}` | Conflict (duplicate MAC, category overlap, dependency blocks) |
| 422 | `{"detail": "..."}` | Schema validation failed; explicit value checks |
| 429 | `{"detail": "Rate limit exceeded: ..."}` | Slowapi limit hit |
| 500 | `{"detail": "..."}` | Unhandled server error |
| 503 | `{"detail": "..."}` | Downstream dependency unavailable (e.g. `radius-server` not running for built-in dictionary queries) |

## 5. Cross-references

- **Modules:** [`docs/modules/`](modules/)
- **Architecture:** [`docs/architecture.md`](architecture.md)
- **Deployment / ports:** [`docs/deployment.md`](deployment.md)
- **Testing:** [`docs/testing.md`](testing.md)
- **Security:** [`docs/security-coverage.md`](security-coverage.md)
