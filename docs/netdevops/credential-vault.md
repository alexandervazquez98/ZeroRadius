# Device access: management data and credential vault

> **Status:** documented (#265). Module key: `device_access`.

Device access stores how ZeroRadius reaches each registered NAS (vendor,
Oxidized model, management address, protocol, port) and the credentials to
log in to it. Config backup and credential rotation read them, so both
modules require Device access to be enabled first.

The FreeRADIUS `nas` table is not changed: management data lives in its own
table, one row per NAS, and RADIUS keeps working the same whether the module
is on or off.

## 1. Management data per NAS

Open **Device Access → NAS management** (admin or superadmin). Every NAS is
listed; a NAS without data shows *Not managed*.

| Field | Meaning | Default |
|---|---|---|
| Vendor | `cisco`, `aruba`, `mikrotik`, `cambium`, `moxa`, ... | required |
| Model | Oxidized model, chosen from the suggestions or typed; saved in lowercase. Automation and credential rotation only support `ios`, `nxos`, `aoscx`, `routeros` and `moxa` | required |
| Management IP | Address used to log in | the NAS address (`nasname`); required when `nasname` is a subnet |
| Protocol | `ssh` or `telnet` | `ssh` |
| Port | TCP port | 22 for SSH, 23 for Telnet |
| Credential profile | Which credentials to use | none |
| Backup enabled | Include the NAS in config backups (#266) | no |

Removing the management data of a NAS never removes the NAS. Deleting a NAS
removes its management data.

A model outside that list can be saved, because config backup supports more
models, but the page warns about it: `Not supported by Automation and
Credential rotation (supported: ios, nxos, aoscx, routeros, moxa)`. Use the
platform name, not the product family: a Moxa EDS switch is `moxa`, not `EDS`.

The **Automation** column of the table shows which NAS the
[automation engine](automation-engine.md) can use: *Supported*, *Unsupported
model*, or *No credential profile*.

### Search

The search box matches part of any column, in upper or lower case: NAS name and
address, category, management IP, vendor, model, protocol, port and credential
profile. `yes` or `no` also selects by the **Backup** column. It covers every
page and combines with the category filter.

The **Credential profiles** tab searches the name and description, and `yes` or
`no` in the two *set* columns. It never matches usernames, passwords or enable
secrets.

### Bulk assignment

- **By category:** applies the fields you fill in to every NAS of a NAS
  category; empty fields keep each NAS's value. NAS without data need vendor
  and model.
- **By CSV:** one row per NAS, matched by `nasname`. Columns: `nasname`,
  `vendor`, `model`, `mgmt_ip`, `protocol`, `port`, `credential_profile`
  (profile name), `backup_enabled` (`yes`/`no`). Same file rules as the NAS
  bulk import (`,` or `;`, UTF-8, 1 MB). Use *dry run* to see the errors per
  row first; rows with errors are skipped. Rows with a model
  that Automation does not support are applied and listed as warnings. Download the template from the page.

## 2. Encryption key

Credentials are encrypted with a key from the environment variable
`ZR_VAULT_KEY`. The key is never stored in the database, so a database dump
or a replica does not expose the credentials.

Generate a key (on the primary):

```bash
docker exec radius-backend python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Add it to `.env` as `ZR_VAULT_KEY=<key>` and recreate the backend:
`docker compose up -d backend`. Then enable **Device access** on the
**Modules** page.

- Without a valid key, enabling the module is refused with the reason, and
  if the key is removed later the module's pages answer *Vault key not
  configured*. Nothing is ever stored in clear text.
- **Back up the key separately from the database backups.** Without it the
  stored credentials cannot be recovered; they would have to be entered again.

### Replacing the key

`ZR_VAULT_KEY` accepts several keys separated by commas: the first encrypts,
all decrypt.

1. Generate a new key and set `ZR_VAULT_KEY=<new>,<old>`; recreate the backend.
2. Save each credential profile again with its password (new values use the new key).
3. Remove the old key: `ZR_VAULT_KEY=<new>`.

## 3. Credential profiles

A profile holds a username, a password and an optional enable secret, and is
assigned to many NAS. **Device Access → Credential profiles**:

- Admins and superadmins see the list; only superadmins create, change or
  delete profiles.
- Credentials are write-only: the page and the API show whether a password
  or enable secret is set, never its value. When editing, leave a password
  empty to keep it; *Clear enable secret* removes the enable secret.
- A profile assigned to NAS cannot be deleted; assign them another profile first.

## 4. Audit

Every change is in the admin audit log, without any secret:

| Action | When |
|---|---|
| `credential_profile_create` / `_update` / `_delete` | a superadmin changes a profile (`new_value` lists the fields changed) |
| `credential_read` | a service (backups, rotation) decrypts a NAS's credentials; records the service, the NAS, the profile and the purpose |
| `nas_management_update` / `_delete` | management data of one NAS, with old and new values |
| `nas_management_bulk_category` / `_bulk_csv` | bulk assignments with counts |

## 5. High availability

Profiles and management data replicate to every node with the database; the
key does not. Only the primary uses credentials (backups and rotation run
there), so the key is needed on the primary. **Copy `ZR_VAULT_KEY` to every
replica that may be promoted**, or set it right after a promotion, before
enabling backups again.

---

Back to the [NetDevOps guide](README.md).
