# NetDevOps guide

Optional modules that add device credential management, configuration backup
and versioning, credential rotation, change control, compliance and standard
automated changes to ZeroRadius (epic #263). The registered NAS are the
inventory; maintained tools (Oxidized, Ansible) access the devices.

> This guide is written as the epic is delivered. The table shows what is
> documented so far.

## Contents

| Part | Document | Issues | Status |
|---|---|---|---|
| Module framework | [modules.md](modules.md) | #264 | Documented |
| Management data and credential vault | [credential-vault.md](credential-vault.md) | #265 | Documented |
| Config backup and versioning | [config-backup.md](config-backup.md), [config-restore.md](config-restore.md) | #266–#269 | Documented (#266–#269) |
| Automation engine | [automation-engine.md](automation-engine.md) | #274 | Documented |
| Credential rotation | [credential-rotation.md](credential-rotation.md) | #270, #271 | Documented |
| Change control | [change-control.md](change-control.md) | #272, #359 | Documented |
| Compliance | [compliance.md](compliance.md) | #273 | Documented |
| Standard automated changes | [standard-changes.md](standard-changes.md) | #275–#278 | Pending |
| Orchestration and observability | [orchestration-observability.md](orchestration-observability.md) | #279–#281 | Metrics and dashboards partly delivered; rest pending |
| Operations (HA, upgrades, backup, troubleshooting) | [operations.md](operations.md) | all | In progress |

## How it fits together

```
 registered NAS ──► ZeroRadius (inventory, permissions, approvals, audit)
                        │                          │
                 read   ▼                   write  ▼
                     Oxidized ──► Git        Ansible (ansible-runner)
                   (config backup)        (rotation, standard changes)
```

- Every module is optional and off by default; a superadmin enables it.
- Device secrets are encrypted at rest with a key outside the database and are
  never returned by the API.
- Oxidized and the automation engine run only on the primary node.
- Device-side configuration (AAA, syslog, NTP on the devices) is out of scope.

## Reading order

Start with [modules.md](modules.md), then follow the table top to bottom: each
part depends on the ones above it.
