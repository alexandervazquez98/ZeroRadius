# Optional modules

The NetDevOps features (epic #263) are optional. A superadmin turns each one
on or off on the **Modules** page; every module is off after an upgrade.

| Key | Module | Requires |
| --- | --- | --- |
| `device_access` | NAS management data and credential vault ([credential-vault.md](credential-vault.md)); needs `ZR_VAULT_KEY` | — |
| `config_backup` | Config backup and versioning | `device_access` |
| `credential_rotation` | Automation engine ([automation-engine.md](automation-engine.md)); needs `ANSIBLE_API_TOKEN` and the `netdevops` profile. Device credential and RADIUS secret rotation (#270, #271) | `device_access` |
| `change_control` | Change records for configuration changes ([change-control.md](change-control.md)) | `config_backup` |
| `compliance` | Golden configuration and drift report | `config_backup` |

A module that requires another can be enabled only after it, and the required
module cannot be disabled while a module that needs it is on. A module with a
precondition (Device access needs a valid vault key) explains why when it
cannot be enabled. Disabling never checks preconditions.

## What "disabled" means

- Its API routes answer `404 Not Found`, as if they did not exist.
- Its pages and menu entries are hidden; opening a page URL goes to the dashboard.
- Its background jobs are stopped (within 30 seconds of the change).

The state is stored in the `modules` table, so it replicates to every node.
Module background jobs run only on the primary (`NODE_ROLE=primary`).

Every change is written to the admin audit log (`module_enable` /
`module_disable`, table `modules`) with the old and new state.

## Adding a feature to a module

Backend (`app/services/modules.py`):

```python
from app.services.modules import register_disabled_hook, register_worker, require_module

router = APIRouter(prefix="/config-backup", dependencies=[require_module("config_backup")])

async def backup_worker():  # runs until cancelled
    ...

register_worker("config_backup", backup_worker)

async def stop_container():  # every pass while the module is disabled; idempotent
    ...

register_disabled_hook("config_backup", stop_container)
```

A new module is one more entry in `MODULES`; no migration is needed because a
missing row means disabled. Use `requires=("device_access",)` when it needs
another module, and `precondition=` for a check that must pass to enable it.

Services that log in to devices get credentials only through
`app.services.device_access.reveal_credentials(db, nas_id, actor=..., purpose=...)`,
which audits every read.

Frontend:

```jsx
// App.jsx
<Route path="config-backup" element={<ModuleGuard module="config_backup"><ConfigBackup /></ModuleGuard>} />

// Layout.jsx nav item
{ name: 'Config Backup', path: '/config-backup', icon: Archive, module: 'config_backup' }
```

API details: [api-reference.md](../api-reference.md).

---

Back to the [NetDevOps guide](README.md).
