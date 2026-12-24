# Restoring a configuration

> **Status:** documented (#269). Runbook for a manual restore from a version
> stored by [Config backup](config-backup.md).

ZeroRadius never pushes a configuration to a device. A restore is a manual
change made by an engineer, with the file downloaded from the panel.

## 1. Before you start

1. **Config Backup → History** on the NAS, then **Compare** the version you
   want with the newest one to see exactly what will change.
2. **Download** the version (`<NAS>-<date>-<commit>.cfg`). The download is
   audited.
3. **Secrets are not in the file.** Passwords, enable secrets, RADIUS/TACACS+
   keys and SNMP communities were replaced by `<secret hidden>` (or removed by
   the device's own export) before the version was stored. Never paste a line
   that holds `<secret hidden>`: it would set that literal text as the secret.
   Remove those lines and set the secrets again from your password manager or
   the credential vault. Models with
   [encrypted originals](config-backup.md#encrypted-originals) are the
   exception: use the original.
4. Keep a console or out-of-band path open: a wrong management or AAA line can
   lock you out of the device.
5. Prefer restoring **only the sections that changed** (from the diff) over a
   full replace.

## 2. Per vendor

### Cisco IOS / IOS-XE (`ios`)

The file is the output of `show running-config` with a header of `!` comment
lines (version, inventory), which the device ignores.

- **Sections:** `configure terminal`, paste the lines from the diff, `end`,
  then check with `show running-config | section <keyword>`.
- **Full replace:** copy the edited file to flash (`copy scp://user@host/file
  flash:restore.cfg`), then `configure replace flash:restore.cfg list`. The
  `list` option prints every line applied. Save with `write memory` once
  verified.

### Cisco NX-OS (`nxos`)

- **Sections:** `configure terminal`, paste, `end`.
- **Full file:** `copy scp://user@host/file bootflash:restore.cfg vrf
  management`, then `copy bootflash:restore.cfg running-config` (a merge,
  not a replace). Save with `copy running-config startup-config`.

### MikroTik RouterOS (`routeros`)

The file is the output of `/export`: `#` comment lines and RouterOS commands.
RouterOS 7 already hides sensitive values in the export.

- **Sections:** paste the commands from the diff in a terminal session.
- **Full restore:** upload the file as `restore.rsc` (Files, or `scp`), then
  `/system reset-configuration no-defaults=yes run-after-reset=restore.rsc`.
  The device restarts and runs the script on an empty configuration, so make
  sure the script brings back the management address. Set passwords and
  secrets again afterwards.

### Moxa managed switches (`moxa`)

The file starts with `!` comment lines (`show version`), followed by the
output of `show running-config`.

- **Sections:** `configure`, paste the lines from the diff, `exit`, then save
  with `copy running-config startup-config`.
- **Full restore:** use the switch's configuration import (see the Moxa user
  manual for your series). Remove the comment and `<secret hidden>` lines
  first.

### Cambium ePMP (`cambiumepmp`)

Use the encrypted original, not the version from Git: it is the only one with
the secrets.

> **Verified on an ePMP 4600:** the radio accepts the original and keeps
> working, without a restart, when its configuration has not changed. Going back
> to an older configuration and restoring a replaced or factory-reset radio are
> not verified: try them on a lab radio first.

1. **Config Backup → History → Original configurations → Download original**,
   with the reason.
2. On the radio, open **Tools → Backup/Restore** and restore the `.json` file.
3. Delete the file from your computer.

### Other vendors

For a model not listed here, the file is the model's output in Oxidized
(see [Supported vendors](config-backup.md#3-supported-vendors)); apply the
changed sections from the diff in the device's configuration mode.

## 3. After the restore

1. Check that management access and RADIUS login still work: log in with a
   RADIUS account and watch the session in ZeroRadius.
2. The device logs a configuration change: ZeroRadius backs it up within a
   minute (section 4 of [config-backup.md](config-backup.md)), and the new
   version appears in the history. **Compare** it with the version you
   restored: the only differences should be the secrets you set again.

---

Back to the [NetDevOps guide](README.md).
