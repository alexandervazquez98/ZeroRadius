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
| Vendor | Chosen from the list: Cisco, Aruba, MikroTik, Moxa or Cambium; *Other…* lets you type another | required |
| Model | Oxidized model, chosen from the ones of the vendor; *Other…* lets you type another; saved in lowercase. Automation and credential rotation only support `ios`, `nxos`, `aoscx`, `routeros` and `moxa` | required |
| Management IP | Address used to log in | the NAS address (`nasname`); required when `nasname` is a subnet |
| Protocol | `ssh`, `telnet` or `https`; `https` only for the model `cambiumepmp` | `ssh` |
| Port | TCP port | 22 for SSH, 23 for Telnet, 443 for HTTPS |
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

- **Selected NAS:** tick NAS in the table, or **Select all** for every NAS that
  matches the search and the category, on all pages. The selection is kept while
  you change filters or pages. The form above the table applies the fields you
  fill in to the selected NAS; NAS without data need vendor and model.
- **By category** (the form below the table, with nothing selected): applies the fields you fill in to every NAS of a NAS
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
3. The [original configurations](config-backup.md#encrypted-originals) are encrypted
   again when the backend starts with the `config_backup` module enabled. Wait for
   `Original configurations: <n> encrypted again with the first key.` in its log, and
   check that no line says that some cannot be read.
4. Remove the old key: `ZR_VAULT_KEY=<new>`.

## 3. Credential profiles

A profile holds a username, a password and an optional enable secret, and is
assigned to many NAS. **Device Access → Credential profiles**:

- Admins and superadmins see the list; only superadmins create, change or
  delete profiles.
- Credentials are write-only: the page and the API show whether a password
  or enable secret is set, never its value. When editing, leave a password
  empty to keep it; *Clear enable secret* removes the enable secret.
- A profile assigned to NAS cannot be deleted; assign them another profile first.

### Password from a RADIUS user

When the account that logs in to the devices is a RADIUS user, set **Password
source** to *RADIUS user*. The profile then stores only the username and reads
the user's current password each time it is used, so a password changed on the
**Users** page needs no change in the profile.

1. **Users → Edit** the RADIUS user → **Allow as service account** (admin or
   superadmin). This adds it to the RADIUS group `zr-service-accounts`.
2. **Device Access → Credential profiles** → *RADIUS user* and choose it
   from the list (superadmin only). The list shows the allowed users; one that
   cannot be used is disabled with the reason.

- The user must be in that group and have exactly one password, stored as
  `Cleartext-Password`. This is checked when the profile is saved and on every
  use; otherwise the page or the run shows the reason.
- Deleting or renaming the RADIUS user takes the old name out of the group, so a
  new user with that name does not inherit it. After renaming, allow the new name
  and update the profile. Its access policies move to the new name.
- The user also needs an active access policy for the devices; without one RADIUS
  rejects every login. The form warns about it.
- If the user becomes unusable in the middle of a RADIUS secret rotation, the
  rotation keeps its state and secrets. Fix the user and rotate that NAS again to
  finish it.
- If the user stops meeting this, no login is tried: automation runs and
  rotations skip the device and show the reason, and its config backup is
  reported as failed. Oxidized removes the file of a device it no longer
  receives from the current tree; the Git history keeps it and the next backup
  brings it back.
- Automation reads the password when each run starts. Config backup picks up a
  change within a minute.
- An enable secret, if needed, is still stored encrypted in the profile.
- Add only accounts made for automation to the group, never a person's user: a
  superadmin could then log in to devices with it.
- The group has no RADIUS attributes. The panel adds it with priority 1000, after
  the user's other groups, so it does not change what they get on login.
- **Before going back to a version without this feature,** change these profiles
  to *Stored in this profile*. The older version ignores the source and would try
  an empty password on the devices, and some lock out after failed logins.

### Service accounts used outside a job

A service account is only for the logins ZeroRadius makes: config backups and
automation runs. The primary compares every accepted login of the group
`zr-service-accounts` with that work, and adds the warning **Service account used
outside a job: `<account>`** to the notification bell when nothing was running on
that device. **It only warns: no login is rejected.** Logins of people are not
checked.

- The message has the account, the device, the time and the source address, when
  the device sends it. MikroTik does; Cisco IOS and Moxa do not.
- It arrives 6 to 7 minutes after the login, because the backup that explains it
  must have time to end.
- There is one per account, device and day (UTC). Every login is in **System
  Audit**, in the tab of the service accounts.
- If nobody used the account by hand, change its password on the **Users** page:
  the profiles that read it from there need no change.
- Not noticed: a login during a backup or run of the same device, or in the 2
  minutes before a backup, which are kept for its retries. Nor one from before the
  last start of the backend: backups are kept in memory.
- Oxidized does not report a backup cut by a restart of its container, so that
  login can be notified.
- It runs while **Device access** is enabled.

## 4. SSH host keys

Automation and config backups check the SSH host key of every device (#389),
with the same stored keys, inside the connection and before authentication.
Telnet and HTTPS are not affected.

- **First connection:** the key the device offers is trusted and stored
  (accepted by `automatic`). Its type and SHA256 fingerprint are shown in
  **Device Access → NAS management**.
- **Later connections:** the stored key type is asked for first. If the device
  offers any other key, also one of another type because it no longer has the
  stored type, **no credentials are sent**. The backup or run fails with
  `SSH host key changed`, the offered key is kept as pending and one
  notification is raised for it. Another offered key raises another one.
- **Accepting:** check the device first. In **Device Access → SSH host keys**,
  an admin or superadmin selects one or several devices and presses **Accept
  selected**. Exactly the fingerprint shown is accepted: if the pending key
  changed meanwhile, the request is refused and the page is loaded again. Then
  back up or run again.
- If the device offers the accepted key again, the pending one is dropped.

### When a key change is expected

| Cause | What to do |
|---|---|
| Device replaced | Accept after checking the serial number or fingerprint on the new device. |
| Factory reset, or keys regenerated | Accept. |
| Firmware upgrade that creates new keys or removes a key type | Accept. After upgrading many devices, check one or two, then accept them together. |
| None of these | Do not accept: another host may be answering at that address. |

### Address changes and deletion

The key belongs to the NAS, not to its address. After a new management IP or
port, the same device keeps working. If another device answers there, it is
refused and the reason names the address the key was accepted at. Removing the
management data keeps the key; deleting the NAS deletes it.

### If the keys cannot be read

Nothing connects unverified: a run ends with `SSH host key store cannot be
read`, and a backup fails with the same reason.

## 5. Audit

Every change is in the admin audit log, without any secret:

| Action | When |
|---|---|
| `credential_profile_create` / `_update` / `_delete` | a superadmin changes a profile (`new_value` lists the fields changed and the password source) |
| `credential_read` | a service (backups, rotation) reads a NAS's credentials, from the vault or a RADIUS user; records the service, the NAS, the profile and the purpose |
| `ssh_host_key_accept` | an administrator accepts a changed SSH host key, with the old and new fingerprint |
| `nas_management_update` / `_delete` | management data of one NAS, with old and new values |
| `nas_management_bulk_category` / `_bulk_selection` / `_bulk_csv` | bulk assignments with counts; the selection also lists the NAS ids |

## 6. High availability

Profiles and management data replicate to every node with the database; the
key does not. Only the primary uses credentials (backups and rotation run
there), so the key is needed on the primary. **Copy `ZR_VAULT_KEY` to every
replica that may be promoted**, or set it right after a promotion, before
enabling backups again: `scripts/backup/restore-files.sh --apply` recovers it from
the [encrypted copy of the server files](../backup-runbook.md#server-files).

---

Back to the [NetDevOps guide](README.md).
