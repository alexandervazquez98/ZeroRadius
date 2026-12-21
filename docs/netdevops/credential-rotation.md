# Credential rotation

> **Status:** device local accounts documented (#270); RADIUS shared secret rotation pending (#271).

Module `credential_rotation`: rotate device credentials and RADIUS shared secrets with per-vendor playbooks, through the [automation engine](automation-engine.md).

## 1. Device local account rotation

Devices check administrator logins against RADIUS first and use a **local account** only when RADIUS does not answer. ZeroRadius manages that local emergency account: one per device, with its own username and password, kept in the vault and rotated by the system.

- **What never changes:** RADIUS users. ZeroRadius logs in to the device with the NAS **credential profile** ([credential-vault.md](credential-vault.md)), which must be a RADIUS service account allowed to manage local accounts. Admins or the SOC own that account; rotation never touches it, and Oxidized keeps using it.
- **What rotates:** the local account. Username `zr` + 6 random letters/digits, password of 16 characters (letters, digits, `-`, `_`; the most some devices accept), both different on every device.

### Rotation order (A → B)

1. A new account B is generated and stored in the vault as *pending* before the device is contacted.
2. B is created on the device with administrator rights, and `show running-config` is read to confirm that the account exists with the expected privilege.
3. Only then B becomes the current account and the previous one, A, is deleted; the configuration is read again to confirm A is gone.
4. If B cannot be confirmed, B is removed and A stays the current account.

The **first rotation** of a device only creates B: accounts that ZeroRadius did not create (for example an existing emergency account) are never deleted. Remove them by hand once the managed account is in place.

| Platform (NAS model) | Account created | Admin level checked | Saved to startup |
|---|---|---|---|
| `ios` | `username B privilege 15 algorithm-type scrypt secret …` | `privilege 15` | yes, when changed |
| `nxos` | `username B password … role network-admin` | `role network-admin` | yes, when changed |
| `aoscx` | `user B group administrators password plaintext …` | `group administrators` | yes, when changed |
| `routeros` | `/user add name=B group=full password=…` | `group=full` | RouterOS saves on its own |
| `moxa` | `username B password … privilege 1` | `privilege 1` | no (`save config` is not run) |

Verified on a Moxa EDS-G516E V6.7. IOS, NX-OS, AOS-CX and RouterOS are built from the vendor syntax and checked offline only; run a dry run and a rotation on one device of each kind before a mass rotation. On AOS-CX, `no user` may ask for a confirmation on some firmware.

On Moxa the account is not saved to the startup configuration: after a reboot the switch loses it until the next rotation. Save the configuration on the switch if the account must survive a reboot.

### Mass rotation

**Credential rotation** page (superadmin):

1. Choose the devices: **all**, a **category**, or selected devices. Only devices with management data, a credential profile and a supported model are listed as supported.
2. **Dry run:** each device is read with the service account; nothing changes. Result per device: `passed`, `failed` (with the reason) or `skipped`.
3. **Confirm rotation for N devices:** creates a rotation job with the devices that passed. A dry run can be confirmed once.

Jobs run one device at a time, waiting the job's rate (default 30 s, 0–3600) between devices. Result per device: `rotated`, `rotated_cleanup_pending` (B is in place but A could not be deleted yet) or `failed`.

### Viewing the local account

Admins, superadmins and helpdesk can **Reveal** the current username and password of a device (button on each row). Every view is recorded in the audit log (`local_credential_reveal`: who, device, when). The **first** view schedules a rotation **8 hours later**; later views do not move it. After that rotation the old password no longer works and the next view shows the new one. Auditors see the list and the jobs but cannot reveal. A reveal is refused on a replica.

## 1.1 API

| Method | Path | Roles | Notes |
|---|---|---|---|
| `GET` | `/credential-rotation/accounts` | admin, superadmin, helpdesk, auditor | Per NAS: `nas_id`, `name`, `nasname`, `category_id`, `category_name`, `platform`, `supported`, `state` (`none`, `active`, `rotating`, `cleanup_pending`, `failed`), `generation`, `last_rotated_at`, `first_revealed_at`, `rotate_due_at`, `last_error`. Query `category_id`. Never secrets. |
| `POST` | `/credential-rotation/nas/{nas_id}/reveal` | admin, superadmin, helpdesk | `{nas_id, username, password, rotate_due_at}`, `Cache-Control: no-store`. `404` `This NAS has no managed local account`; `409` on a replica. |
| `POST` | `/credential-rotation/jobs` | superadmin | Dry run: `{scope: all|category|nas, category_id, nas_ids, rate_seconds}`. `422` `No NAS in scope`; `409` on a replica. |
| `GET` | `/credential-rotation/jobs`, `/credential-rotation/jobs/{id}` | admin, superadmin, helpdesk, auditor | `kind` (`dry_run`, `rotate`, `auto`), `state`, `results` per NAS. |
| `POST` | `/credential-rotation/jobs/{id}/confirm` | superadmin | Rotation job with the NAS that passed. `409` `Only a finished dry run can be confirmed` / `This dry run was already confirmed`; `422` `No NAS passed the dry run`. |

## 2. RADIUS shared secret rotation

_Pending (#271)._ Order of changes on the device and in ZeroRadius so authentication never breaks.

## 3. Failures and rollback

Local accounts (#270):

| Situation | Result |
|---|---|
| B rejected or not confirmed | B is removed; A stays current (`failed`). |
| B could not be removed either | B is kept as the account to delete (`cleanup_pending`); the next rotation removes it before anything else. |
| A could not be deleted | B is current, A is kept to delete (`cleanup_pending`); retried first by the next rotation. |
| Device unreachable during the change, or backend restart | B stays *pending*; the next rotation reads the device first and continues from what it finds. A is never deleted before B is confirmed and stored. |
| Automatic rotation after a view fails | Retried one hour later. |

RADIUS shared secrets (#271): _pending._

## 4. Audit

| Action | When |
|---|---|
| `local_credential_reveal` | someone views a device's local account (who, device, when) |
| `local_credential_rotation` | each device of a rotation job, with its result; `system` for automatic rotations |
| `credential_read` | the service account is decrypted for each device run |

No entry contains a password. Each device run is also an **Automation** run record, with the output masked.

---

Back to the [NetDevOps guide](README.md).
