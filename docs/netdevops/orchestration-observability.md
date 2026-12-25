# Orchestration and observability

> **Status:** section 3 partly delivered (#281); sections 1 and 2 pending (#279, #280).

Automatic rollback, validation in CI and monitoring of the NetDevOps modules.

## 1. Automatic rollback

_Pending (#279)._ When post-checks fail.

## 2. Validation on every pull request

_Pending (#280)._ Templates and playbooks tested against the lab.

## 3. Metrics and dashboards

The panel's `/api/metrics` ([monitoring.md](../monitoring.md)) also carries the state of the NetDevOps modules. Setup is the same: no new setting, token or service.

- Only the **primary** exports these series, so a replica's copy of the data cannot raise an alert twice.
- A module that is off exports nothing, so it raises no alert.
- Labels hold the NAS id and name (short name, or the address when it has none), and fixed words. Never error texts, user names or secrets.
- A query that fails loses only its section; the other series are still served, and `zr_netdevops_metrics_up` turns 0.

### Series

| Series | Module | Meaning |
|---|---|---|
| `zr_device_backup_stale{nas_id,nas}` | `config_backup` | NAS with backups on: 1 when the last successful backup is older than 24 h or there never was one |
| `zr_device_backup_failing{nas_id,nas}` | `config_backup` | 1 while its backups are failing |
| `zr_device_backup_last_success_timestamp_seconds{nas_id,nas}` | `config_backup` | Unix time of the last successful backup (`time() -` it is the age); absent when there never was one |
| `zr_device_credential_last_rotation_timestamp_seconds{nas_id,nas,target}` | `credential_rotation` | Unix time of the last recorded rotation; `target` is `local_account` or `radius_secret` |
| `zr_device_credential_rotation_failed{nas_id,nas,target,state}` | `credential_rotation` | 1 when the rotation failed, is incomplete or is stuck; one series per NAS that has a rotation record |
| `zr_automation_runs{playbook,state}` | `credential_rotation` | Recorded automation runs (a count of the stored records) |
| `zr_ssh_host_keys_pending` | `device_access` | SSH host keys waiting for approval |
| `zr_change_records{type,status}` | `change_control` | Change records; `status` is `active` or `cancelled` |
| `zr_config_changes{result}` | `change_control` | Stored configuration changes, `registered` or `unregistered` |
| `zr_device_compliance_drift{nas_id,nas}` | `compliance` | 1 when the last backup breaks a rule without an exception, 0 when it breaks none; absent while there is no backup or it is not checked yet |
| `zr_compliance_devices{status}` | `compliance` | NAS with rules by [status](compliance.md#2-drift-report); their total is the base of the compliance share |
| `zr_netdevops_metrics_up{section}` | any | 1 when that section was read, 0 when its query failed |

**Credential age** is only known for rotations ZeroRadius recorded. A device that was never rotated has no age series: its credential is older than ZeroRadius can tell. The age can also be off when a secret was changed by hand on the NAS page (not counted), after a manual review resolved as *new* (dated at the resolution) and after an interrupted local account rotation that was resumed later (dated at the resume).

**Rotation failed** is 1 for:

- local account: state `failed` or `cleanup_pending` (an account that should be gone is still on the device), or an error kept by the last attempt;
- RADIUS secret: state `failed` or `manual`, or `reverted` with its error (0 when a superadmin closed the manual review);
- either: `rotating` or `verifying` without progress for more than 1 hour.

A rotation refused before the device record changes (for example a NAS that stopped being eligible) appears only in the job results, not here. A dry run never changes these series.

### Alerts and dashboard

`DeviceBackupStale`, `CredentialRotationFailed`, `DeviceNotCompliant` and `NetDevOpsMetricsFailed` are in `monitoring/prometheus/rules/zeroradius.yml`; each device has its own alert, named in the subject and text ([alert table](../monitoring.md#alerts)). `DeviceBackupStale` waits 15 minutes, so a device whose backup was just enabled can get its first one. `DeviceNotCompliant` keeps firing for 5 minutes after its series disappears, so a new backup waiting for its check does not resolve and repeat the alert. An accepted deviation raises none.

Grafana provisions the **NetDevOps** dashboard: stale and failing backups, backup age, failed rotations, credential age, pending host keys, automation runs, changes, and the devices that do not comply.

### Upgrading

Update the primary, then update `monitoring/` on the monitoring host and run `docker compose restart prometheus` to load the new rules (Grafana picks up the dashboard by itself). Devices that already have no recent backup, or a failed rotation, alert right after that.

### Not yet measured

These come with their own issues: rollbacks (#279) and the share of changes made through the standard change catalog (#275).

---

Back to the [NetDevOps guide](README.md).
