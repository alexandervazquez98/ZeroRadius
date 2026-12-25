# Config backup and versioning

> **Status:** documented (#266–#269). Restore procedures: [config-restore.md](config-restore.md).

Module `config_backup`: Oxidized reads the registered NAS from ZeroRadius and stores every configuration in Git.

## 1. How it works

[Oxidized](https://github.com/ytti/oxidized) runs in its own container,
`radius-oxidized` (image `oxidized/oxidized:1.0.0`), on the primary only.

```
 ZeroRadius backend                         Oxidized container
 ──────────────────                         ──────────────────
 nas + nas_management + credential profile
   └─ GET /internal/oxidized/nodes  ◄────── http source (every reload)
 nas_backup_status
   ◄─ POST /internal/oxidized/events ─────── exec hook (each run)
 module worker ── start / reload / stop ──►  container
                                             Git repository (volume oxidized_data)
                                               └─ optional push to a remote
```

- **Node list.** Oxidized reads the NAS to back up from the backend. A NAS is
  backed up when it has management data with **Backup** on, a credential
  profile and a management address (the management IP, or the `nasname`
  when it is a single address). No Oxidized file lists the devices: a NAS
  added or changed on the **Device Access** page is picked up within a
  minute.
- **Node names** are `nas-<id>`, so renaming a NAS does not start a new file
  in Git. The panel shows the NAS name.
- **RADIUS user profiles.** When a profile takes its password from a
  [RADIUS user](credential-vault.md#password-from-a-radius-user), a new password
  is picked up within a minute. If the user cannot be used, its NAS are left out
  of the list and shown as failed with the reason.
- **Credentials** are decrypted only to build the node list. Each fetch is
  audited once as `credential_read` by `oxidized`, with the number of NAS.
  Oxidized keeps them in memory; they are never written to its files, the
  repository or the logs, and `remove_secret` strips passwords, keys and
  SNMP communities from the stored configurations.
- **Results.** After each run Oxidized reports to the backend: success, failure
  (with the error, credentials removed) and, when the configuration changed,
  the Git commit. The panel shows them on the **Config Backup** page.
- **Git.** One repository (`single_repo`), one file per NAS, one commit per
  detected change. A run that finds no change makes no commit. NAS removed
  from the list are removed from the repository (`clean_obsolete_nodes`); the
  history keeps them.
- **The container follows the module.** While `config_backup` is enabled the
  primary's backend starts the container and tells it to reload the node list
  when the NAS change; when the module is disabled it stops it. Restarting
  the backend restarts Oxidized too.

The internal endpoints need the `X-ZR-Oxidized-Token` header
(`OXIDIZED_API_TOKEN`) and accept requests only from the Oxidized container.
The panel's proxy answers `404` for `/api/internal/`. The node list travels
in clear text over the internal compose network only; no port is published.

## 2. Enabling the module

Requirements: the **Device access** module enabled with credential profiles
(see [credential-vault.md](credential-vault.md)).

1. Add to the primary's `.env`:

   ```ini
   # Shared secret between the backend and Oxidized (letters, digits and . _ ~ -).
   OXIDIZED_API_TOKEN=<openssl rand -hex 32>
   # Start the Oxidized container with the stack.
   COMPOSE_PROFILES=netdevops
   # Optional: seconds between backups of each NAS (default 3600).
   # OXIDIZED_INTERVAL=3600
   ```

   If `COMPOSE_PROFILES` already lists profiles (for example `metrics`),
   add `netdevops` to the list: `COMPOSE_PROFILES=metrics,netdevops`.

2. Recreate the stack so the backend reads the token and the container exists:

   ```bash
   docker compose up -d
   ```

3. On **Device Access → NAS**, give each NAS its model, credential profile and
   turn **Backup** on.
4. On **Modules**, enable **Config backup**. It is refused with
   `OXIDIZED_API_TOKEN is not set` or `Oxidized is not installed: start the
   stack with the netdevops profile` until steps 1–2 are done.
5. Within a minute the container is running and the first run starts. Open
   **Config Backup**: each NAS shows its last successful backup. A NAS with no
   successful backup in 24 hours is flagged **Stale**.

The search box matches part of any field, in upper or lower case, over every
page: NAS name and address, category, status, last error and commit (its first 4 or more characters). For admins
and superadmins it also matches the management data: vendor, model, management
IP, protocol, port and credential profile.

A NAS with a **new configuration** has a green glow around its row
and a **New** label with the time it was stored. It stays until someone selects
**ACK** or reads that version (view, compare or download); that turns it off for
everyone. Reading an older version does not. The next stored change turns it on
again. The database keeps who acknowledged the last one and when
(`nas_backup_status`), and **ACK** is also written to the audit log
(`config_ack`). Configurations stored before the upgrade are not shown as new.

### Backing up a NAS now

Admins and superadmins can select **Back up now** on a NAS row instead of
waiting for the next run. The row shows **Requested** until the result arrives,
then **ok** or **failed** with the error; the page updates by itself.

- The request goes to the front of the Oxidized queue. If that NAS is already
  being backed up, Oxidized does not queue it again and the result of that run
  ends the request: to be sure that a change just made is stored, wait for it
  and request another. The [checkpoints](change-control.md#3-checkpoints) of a
  change record do this by themselves.
- No new version is stored when the configuration did not change.
- It needs Backup on, a credential profile and Oxidized running; otherwise the
  page says what is missing. A NAS just added can take a minute to be accepted.
- Pending requests are kept in memory: restarting the backend clears the
  **Requested** label, not the request in Oxidized. If Oxidized restarts, the
  request is lost and the label stays until the next run of that NAS.
- Each request is written to the audit log (`config_backup_request`).

### Pushing the repository to a remote

Optional. Set `OXIDIZED_GIT_REMOTE` (for example
`git@git.example.net:netops/device-configs.git`) and put the SSH key in
`config/oxidized-ssh/id_rsa` (PEM format, `-----BEGIN RSA PRIVATE KEY-----`;
create it with `ssh-keygen -t rsa -m PEM`) with its `id_rsa.pub` next to it. Each commit is pushed after it
is stored. The remote must not receive commits from anywhere else: a push
that is not a fast-forward is rejected.

### Reading the repository

```bash
docker exec -u oxidized radius-oxidized git -C /home/oxidized/.config/oxidized/repo/configs.git log --stat
docker exec -u oxidized radius-oxidized git -C /home/oxidized/.config/oxidized/repo/configs.git show HEAD
```

The panel shows the same history without shell access (section 5).

## 3. Supported vendors

Set the Oxidized model of each NAS on **Device Access → NAS**:

| Vendor | Oxidized model |
|---|---|
| Cisco IOS / IOS-XE | `ios` |
| Cisco NX-OS | `nxos` |
| ArubaOS-CX | `aoscx` |
| ArubaOS (controllers) | `aosw` |
| MikroTik RouterOS | `routeros` |
| Cambium ePMP | `cambiumepmp` (shipped with ZeroRadius, see below) |
| Moxa managed switches | `moxa` (shipped with ZeroRadius, see below) |

The model must be one of Oxidized's
[supported models](https://github.com/ytti/oxidized/blob/master/docs/Supported-OS-Types.md);
Only models that log in over SSH or Telnet work, plus `cambiumepmp` over HTTPS:
the Oxidized `cambium` model (PMP web interface) is not supported. An unknown model fails that NAS's backup and the error appears in the panel.
### Moxa

Stock Oxidized has no Moxa model, so ZeroRadius ships one:
`scripts/oxidized/model/moxa.rb`, copied into the container's
`~/.config/oxidized/model/` at every start. Set the NAS model to `moxa`.

| Series | Firmware | Status |
|---|---|---|
| EDS-G516E | V6.7 | Verified (SSH) |
| Other EDS / IKS series with the same CLI (`terminal length 0`, `show running-config`) | V6.x | Expected to work, not verified |

- The account needs read access to `show running-config`. A RADIUS login
  through ZeroRadius works like a local user.
- Stored: `show version` (as a comment) and `show running-config`.
- Removed before storing: the `Building configuration ...` line and the
  passwords, RADIUS/TACACS+ shared keys and SNMP communities
  (`remove_secret`).
- No volatile lines: two exports without a change are identical, so an
  unchanged switch makes no commit.
- The switch accepts one SSH session at a time and refuses logins for 15–30 s
  after a failed one: a wrong password in the credential profile shows as a
  connection failure for the next runs too.

### Cambium ePMP

ZeroRadius ships its own `cambiumepmp` model
(`scripts/oxidized/model/cambiumepmp.rb`), which replaces the stock one: the
stock model removes no secret. Choose how it logs in with **Protocol** in
Device Access → NAS management:

| Protocol | How | Account |
|---|---|---|
| **HTTPS** (recommended) | The export of the web interface (**Tools → Backup/Restore**, text format) | RADIUS or local, administrator level |
| SSH | `config show json`; **SSH Access** must be enabled on the radio | Local only |

- For RADIUS, the access policy must return `Cambium-ePMP-UserLevel = 3`. Over
  SSH the radio asks ZeroRadius, gets an Access-Accept and still refuses the
  login (`Authentication failed`), so a RADIUS account needs HTTPS.
- The radio's certificate is not checked, because it is self-signed: use HTTPS
  only on the management network. SSH host keys, in contrast, are checked
  ([SSH host keys](credential-vault.md#4-ssh-host-keys)).
- In Git the configuration is stored as indented JSON. The value of every field
  whose name contains `pass`, `pwd`, `secret`, `communit`, `psk`, `token`,
  `key`, `cred` or `hash`, or ends in `pw`, `pem` or `Pin`, is replaced by `<secret hidden>`,
  and so is any private key. It hides some settings that are not secret; the
  original has them. A secret in a field with any other name is not recognized:
  check the first version of each firmware.
- The original, with its secrets, is stored encrypted: see
  [Encrypted originals](#encrypted-originals).
- An incomplete answer fails the backup instead of being stored.
- No volatile fields: two exports without a change are identical, so an
  unchanged radio makes no commit.

| Radio | Protocol | Status |
|---|---|---|
| ePMP 4600 | HTTPS, RADIUS account | Verified |
| ePMP 4600 | SSH, local account | Not verified |
| Other ePMP | HTTPS or SSH | Expected to work, not verified |

**Upgrading from a version with the stock model.** Two things to expect for
each ePMP radio:

1. The first backup makes one commit with the whole file changed, because the
   format is new. With change control enabled it can appear as an unregistered
   change.
2. Versions stored before still hold the radio's secrets in Git, and in
   `OXIDIZED_GIT_REMOTE` if it is set. Anyone who can read the history can read
   them: **change those passwords, keys and communities on the radios.**

An enable secret in the credential profile is used as `enable` for models
that need it (Cisco IOS, Aruba).

## 4. Backups on configuration change

Besides the scheduled run (`OXIDIZED_INTERVAL`), a NAS is backed up shortly
after its syslog reports a configuration change, so each commit sits next to
the moment of the change. The NAS must send its syslog to ZeroRadius
([syslog ingestion](../architecture.md#24-syslog-ingestion)) and have Backup on.

| Vendor | Message that triggers a backup |
|---|---|
| Cisco IOS / IOS-XE | `%SYS-5-CONFIG_I` (leaving configuration mode) |
| Cisco NX-OS | `%VSHD-5-VSHD_SYSLOG_CONFIG_I` |
| MikroTik RouterOS | topic `system`: `... added by <user>`, `changed by`, `removed by`, `moved by` |
| Moxa managed switches | `Configuration change activated`, followed by `by [<source>]` on newer firmware |

Aruba and Cambium are backed up on the schedule only.

- The syslog's source address must be the NAS's `nasname` or its management
  IP.
- The first change schedules one backup request after
  `OXIDIZED_CHANGE_DELAY_SECONDS` (default `60`). Changes that arrive in the
  meantime are covered by the same request, so a burst of edits makes one
  backup of the final configuration. A change after the request makes a new one.
- The request asks Oxidized to back that node up next; the run and its commit
  then appear on the **Config Backup** page like any other.
- Syslog keeps being stored when Oxidized is down or the module is disabled:
  the request is skipped and logged by the backend
  (`Config backup: could not request a backup of NAS ...`).

```ini
# .env on the primary (optional)
OXIDIZED_CHANGE_DELAY_SECONDS=60
```

The scheduled run is still the safety net: syslog travels over UDP and a
message can be lost.

### Retries when the device cannot be reached

A backup requested for a configuration change can fail because the device does
not take the connection. A Moxa switch accepts one SSH session at a time, so
this happens while the administrator who saved the change is still logged in.

- ZeroRadius requests the backup again 2, 5 and 15 minutes after that first
  failure is reported (counted from the failure, not from each other), then
  stops and leaves it to the scheduled run.
- Only connection errors are retried: connection closed, refused, reset or
  timed out, and host or network unreachable. An authentication failure is
  never retried, and ends pending retries: repeating a wrong password can lock
  the account. Errors that are not recognized are not retried either.
- Failures of scheduled backups and of **Back up now** do not start retries.
  While a change request has no result yet, the next failure of that NAS counts
  as its result, even if that run was already going.
- Any successful backup of the NAS cancels its pending retries. A new change
  during the wait is still backed up, without starting a second set of retries.
- Nothing is requested if, when the retry is due, the module is disabled,
  Backup is off for the NAS, it has no credential profile or it was deleted.
- The failure notification does not change: one per outage (section 5).
- Pending retries are kept in memory. Restarting the backend drops them and the
  scheduled run covers the change.
- This applies to every vendor in the table above.

Oxidized tries each request several times and reports the last error. A device
that blocks logins after a wrong password (Moxa, 15-30 s) can report a
connection error for it, which is then retried: at most three more requests.

### Moxa switches

Requirements: the switch sends its syslog to ZeroRadius, with
configuration-change events included, and has Backup on.

The source between brackets names where the change was made: the web interface
(for example `[WEB VLAN]`), SSH (`[by CLI]`, `[CLI Save]`) or a firmware
upgrade (`[upgrade config]`). Logins (including the backup's own), link up/down,
RSTP and `Warm start` messages do not request a backup.

| Series | Firmware | Message observed |
|---|---|---|
| EDS-G516E | V6.4, V6.7 | With the `by [<source>]` suffix |
| Older firmware (version not recorded) | | Without suffix |

Use the same firmware on all switches. Other series and firmware versions were
not verified.

Not verified on a real switch:

- That a change made over SSH produces a new version within about two minutes.
  A change made in the web interface was tested on a real switch and gave a new
  version in about 70 s.
- Whether every SSH change is reported when it is applied, or some only when
  the configuration is saved.
- Whether `show running-config` already holds a web interface change when the
  message arrives.
- That a retry succeeds after the administrator closes the SSH session. With the
  session still open the switch closes the backup's connection; see
  [the retries](#retries-when-the-device-cannot-be-reached).

## 5. History, diffs and notifications

**Config Backup → History** on a NAS row opens its stored configurations,
newest first. Admins, superadmins and **auditors** can open it: an auditor
sees who changed what and when without access to the Git server or the
primary.

| Column | Content |
|---|---|
| Date | When Oxidized stored the version (local time; UTC on hover) |
| Commit | First 8 characters of the Git commit |
| Changes | The configuration-change syslog messages of that NAS (section 4) received after the previous version and up to this one, for example `Configured from console by alex on vty0`: the user and the line come from the device |
| Author | Who made those changes: **Automatic**, **AI assistant**, the RADIUS user, **Local account** or **Unknown** ([rules](change-control.md#who-made-a-change)) |
| View | The full version in the page, with line numbers, search and copy |
| View changes | The version next to the one listed before it (not on the last row) |
| Download | The version as a `.cfg` text file |

- The history is read from the Oxidized container, so it needs the module
  enabled and the container running; otherwise the page shows
  `Oxidized is not running`. The last 50 versions are listed.
- A version with no change message still differs from the previous one: the
  change was made where the device sends no syslog (for example a web UI), or
  its syslog does not reach ZeroRadius.
- **Author** is the one stored with the version when Change control was enabled
  as it arrived. Otherwise it is worked out each time the history is read, from
  the messages and the accounts that exist then, so removing or changing an
  account can change it.
- **Compare** shows two versions side by side: the older one on the left,
  removed lines in red, added lines in green, changed lines highlighted on both
  sides, and unchanged runs folded to three lines of context. **Full
  configuration** shows every line; **Changes only** folds them again.
- **View current** on the Config Backup page opens the newest version. It is the
  last stored backup, with its date, not a live reading of the device.
- **View** and **Full configuration** are written to the audit log
  (`config_view`, with the commits).
- **Download** is written to the audit log (`config_download`, with the
  commit). Secrets were removed when the version was stored, so a downloaded
  file never holds them: see [config-restore.md](config-restore.md).

### Encrypted originals

A version in Git has no secrets, so it cannot restore a device by itself. For
the models that support it (today `cambiumepmp`), ZeroRadius also keeps the
configuration exactly as the device exported it.

- It is encrypted with the vault key (`ZR_VAULT_KEY`) in the table
  `config_originals`, never in Git. Without a valid key nothing is stored and
  the Git backup continues.
- A new one is stored only when the configuration changed. The last 10 of each
  NAS are kept; deleting the NAS deletes them.
- **Config Backup → History → Original configurations** lists them, for admins
  and superadmins only. **Last seen on the device** is the last backup that
  brought that same configuration: if it is older than the last backup, the
  originals are not arriving. The reason is in the log of `radius-oxidized`
  (`original configuration not stored`).
- **Download original** asks for a reason and is written to the audit log
  (`config_original_download`). The file holds the device's passwords and
  keys: delete it after the restore.
- **If the vault key is lost, the originals are lost.** Keep a copy of it away
  from the server and from the database backups.

### Notifications

Through the notification bell (#197), visible to admins and superadmins:

| Notification | Level | When |
|---|---|---|
| Configuration changed: `<NAS>` | info | Oxidized stored a new version (one per commit) |
| Config backup failed: `<NAS>` | error | The first failed backup after a success, or the first one ever. Further failures are not notified until a backup succeeds, so a NAS that is down for a day produces one notification, not one per run |
| Config backup older than 24 h: `<NAS>` | warning | The last successful backup is more than 24 h old; once per last success. A NAS that never succeeded is reported by the failed notification only |

The failed and older-than-24 h checks run in the backend while the module is
enabled; nothing is notified while it is disabled.

## 6. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Enabling Config backup answers `OXIDIZED_API_TOKEN is not set` | Add the token to `.env` and recreate the backend (`docker compose up -d backend`). |
| Enabling answers `Oxidized is not installed: ...` | The stack runs without the `netdevops` profile: add it to `COMPOSE_PROFILES` and `docker compose up -d`. |
| Enabling answers `Cannot reach Docker to manage Oxidized` | The backend cannot reach `/var/run/docker.sock`. |
| Service **missing** or **stopped** on the Config Backup page | As above; while the module is enabled, a stopped container is started again by the backend within a minute. |
| A NAS never appears | It needs Backup on, a credential profile and a management address. A subnet `nasname` needs a management IP. |
| `Timeout::Error` or `Errno::ECONNREFUSED` | The management IP or port is wrong, or a firewall blocks the primary. |
| `Net::SSH::HostKeyError: SSH host key changed` | The device offered another key than the accepted one, and nothing was sent. See [SSH host keys](credential-vault.md#4-ssh-host-keys). |
| `SSH host key store cannot be read` | Oxidized could not ask the backend: check that the backend is healthy. |
| `Net::SSH::AuthenticationFailed` | Wrong username or password in the credential profile. |
| `Logged in, but the prompt was not recognized` | The credentials are correct. The error ends with the last text the device sent: check that the NAS model is the right one and that the text ends with the device prompt. A Cisco IOS banner without a line break at its end is supported over SSH. |
| A Cisco NAS fails after login | Missing or wrong enable secret. |
| History answers `Oxidized is not running` | Enable the module; the backend starts the container within a minute. |
| Every NAS fails at once | `docker logs radius-oxidized`; the node list fetch must answer `200`. A `401` means the token differs between `.env` and the running container: recreate both. |

Oxidized's own log is `docker logs radius-oxidized`. Its config is generated at
each start from the environment; do not edit it in the container.

---

Back to the [NetDevOps guide](README.md).
