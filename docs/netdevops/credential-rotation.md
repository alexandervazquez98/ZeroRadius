# Credential rotation

> **Status:** documented (#270, #271).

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
| `POST` | `/credential-rotation/jobs` | superadmin | Dry run: `{scope: all|category|nas, category_id, nas_ids, rate_seconds, target: local_account|radius_secret}` (`target` defaults to `local_account`; the confirmation keeps it). `422` `No NAS in scope`; `409` on a replica. |
| `GET` | `/credential-rotation/jobs`, `/credential-rotation/jobs/{id}` | admin, superadmin, helpdesk, auditor | `kind` (`dry_run`, `rotate`, `auto`), `state`, `results` per NAS. |
| `GET` | `/credential-rotation/radius-secrets` | admin, superadmin, helpdesk, auditor | Per NAS: `eligible`, `reason`, `state` (`none`, `rotating`, `verifying`, `done`, `reverted`, `failed`, `manual`), `last_rotated_at`, `last_error`. Never secrets. |
| `POST` | `/credential-rotation/radius-secrets/{nas_id}/reveal` | superadmin | NAS in `manual` only: `{nas_id, current, new, previous}`, `no-store`, audited. `409` otherwise. |
| `POST` | `/credential-rotation/radius-secrets/{nas_id}/resolve` | superadmin | Closes a manual review and deletes the stored copies. Body `{"outcome": "new" \| "previous"}` (the secret the device ended with): `new` sets the state to `done` and **Last rotated** to now, `previous` sets it to `reverted`. `422` without a valid outcome; `409` when not in `manual`. |
| `POST` | `/credential-rotation/jobs/{id}/confirm` | superadmin | Rotation job with the NAS that passed. `409` `Only a finished dry run can be confirmed` / `This dry run was already confirmed`; `422` `No NAS passed the dry run`. |

## 2. RADIUS shared secret rotation

ZeroRadius owns both sides of the shared secret of a NAS: the device configuration and the `nas` table. **RADIUS secrets** tab of the **Credential rotation** page.

### Requirements

- `RADIUS_SERVER_ADDRESSES` in the primary's `.env`: the IPs of the ZeroRadius RADIUS nodes **as the devices see them** (1 to 4, comma-separated), for example the primary and the replica. Only the device entries that point to these addresses change; other RADIUS servers configured on the device are left alone. Without it the tab lists every NAS as not eligible and no device is contacted.

  ```ini
  RADIUS_SERVER_ADDRESSES=192.0.2.10,198.51.100.20
  ```

- The NAS is registered with a **single IP**. Ranges (CIDR) and hostnames are not eligible: one secret shared by many devices cannot change on all of them at once.
- Management data, a credential profile and a supported model (Device Access). The credential profile must be a **RADIUS** account: its login is the authentication test.

### Order

1. The new secret (32 letters and digits) and the current one are stored in the vault before the device is contacted.
2. The device: the key of every RADIUS entry that points to `RADIUS_SERVER_ADDRESSES` changes, the entries are confirmed in the configuration, and the configuration is saved (Moxa included). On Moxa the change, the save and the confirmation run in **one SSH session**: the switch authenticates each login through RADIUS, so no new login works between this step and the next one.
3. ZeroRadius: `nas.secret` takes the new value (it replicates to the replica).
4. Wait `RADIUS_CLIENT_LIFETIME` + 30 s (90 s by default) for FreeRADIUS to drop the cached client secret.
5. Verification: a new login with the credential profile, which is a real RADIUS authentication with the new secret on both sides. A login that does not answer is retried once after 15 s.

**During steps 2–4 the device's authentications may fail for up to a minute** (administrator logins and, on access points or 802.1X switches, the users connected to them). Rotate one device at a time, outside busy hours.

| Platform | Command per ZeroRadius server entry | Saved |
|---|---|---|
| `ios` | `radius server <name>` / `key …` (entries with `address ipv4 <ip>`); legacy `radius-server host <ip> auth-port … acct-port … key …` | `write memory` when changed |
| `nxos` | `radius-server host <ip> key …` | when changed |
| `aoscx` | `radius-server host <ip> key plaintext …` | when changed |
| `routeros` | `/radius set [find address=<ip>] secret=…` | RouterOS saves on its own |
| `moxa` | `authentication radius login 1stserver|2ndserver shared-key …` (slot found by its `server-ip`) | `save config` |

The `check` step (dry run) was verified on a Moxa EDS-G516E V6.7. The change itself is built from the vendor syntax and checked offline. **Before any bulk rotation, rotate a single device of each platform and confirm it ends `done`**: a device that stores the key differently (for example, cut to a shorter maximum length) ends in manual review, and in bulk every device of that model would. IOS legacy entries keep their ports; other options of the line (timeout, retransmit) are not kept.

The replica reads `nas.secret` through database replication: if it lags more than the wait, a device that fails over to the replica during the rotation may be rejected until it catches up.

## 3. Failures and rollback

Local accounts (#270):

| Situation | Result |
|---|---|
| B rejected or not confirmed | B is removed; A stays current (`failed`). |
| B could not be removed either | B is kept as the account to delete (`cleanup_pending`); the next rotation removes it before anything else. |
| A could not be deleted | B is current, A is kept to delete (`cleanup_pending`); retried first by the next rotation. |
| Device unreachable during the change, or backend restart | B stays *pending*; the next rotation reads the device first and continues from what it finds. A is never deleted before B is confirmed and stored. |
| Automatic rotation after a view fails | Retried one hour later. |

RADIUS shared secrets (#271):

| Situation | Result |
|---|---|
| Verification fails | `nas.secret` goes back to the previous secret and is checked again: `reverted` when the device still uses it. |
| The previous secret does not work either, the change was applied to only some entries, or the device cannot be checked | `manual`: the NAS is not rotated again until a superadmin resolves it. |
| Every entry took the new secret, but it was not confirmed in the configuration (any platform), or saving or re-reading it failed (Moxa) | The rotation continues with the new secret. When the login works it ends `done` with a warning in **Last error**: check that the device saved its configuration, or a reboot brings the previous secret back. |
| Moxa: the session broke after a key was sent and before the answer | `manual`, keeping both secrets: the device may hold either one. |
| The device refused the change | `nas.secret` is not touched: `failed` when the device still logs in, `manual` otherwise. |
| Backend restart during a rotation | The next run reads the device and decides with the same rules. |

**Manual review:** a superadmin uses **Show secrets** (current, new and previous; audited as `radius_secret_reveal`) to find the one the device holds, logs in with the device's local account ([section 1](#1-device-local-account-rotation)) if needed, sets the device and the NAS (NAS page) to the same secret, then **Mark resolved**, choosing whether the device ended with the **new** or the **previous** secret. This records the outcome (`done` with its date, or `reverted`; audited as `radius_secret_resolve`) and deletes the stored copies.

## 4. Audit

| Action | When |
|---|---|
| `local_credential_reveal` | someone views a device's local account (who, device, when) |
| `local_credential_rotation` | each device of a rotation job, with its result; `system` for automatic rotations |
| `credential_read` | the service account is decrypted for each device run |
| `radius_secret_rotation` | `nas.secret` changed or restored by a rotation (never the secret) |
| `radius_secret_rotation_result` | each device of a RADIUS secret job, with its result |
| `radius_secret_reveal` / `radius_secret_resolve` | a superadmin shows the secrets of a NAS in manual review / closes the review |

No entry contains a password. Each device run is also an **Automation** run record, with the output masked.

---

Back to the [NetDevOps guide](README.md).
