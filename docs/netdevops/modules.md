# Optional modules

The NetDevOps features (epic #263) are optional. A superadmin turns each one
on or off on the **Modules** page; every module is off after an upgrade.

| Key | Module |
| --- | --- |
| `config_backup` | Config backup and versioning |
| `credential_rotation` | Device credential and RADIUS secret rotation |
| `change_control` | Change records for configuration changes |
| `compliance` | Golden configuration and drift report |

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
from app.services.modules import register_worker, require_module

router = APIRouter(prefix="/config-backups", dependencies=[require_module("config_backup")])

async def backup_worker():  # runs until cancelled
    ...

register_worker("config_backup", backup_worker)
```

A new module is one more entry in `MODULES`; no migration is needed because a
missing row means disabled.

Frontend:

```jsx
// App.jsx
<Route path="backups" element={<ModuleGuard module="config_backup"><Backups /></ModuleGuard>} />

// Layout.jsx nav item
{ name: 'Backups', path: '/backups', icon: Archive, module: 'config_backup' }
```

API details: [api-reference.md](../api-reference.md).

---

Back to the [NetDevOps guide](README.md).
