# Device restarts

The **Device Restarts** page lists the restarts that devices report by syslog,
with weekly and monthly totals by user, by NAS and by type, and a CSV export.
Every panel role can read it. It is not an optional module.

## How a restart is recorded

Detection runs on each syslog batch after it is stored (`POST /syslog/ingest`),
so no report scans `syslog_events`. A batch without restart messages is only
matched in memory and makes no database query. A detection failure is logged and
never fails the ingest. Restarts received before the upgrade are not recorded.

| Type | Meaning |
|---|---|
| By command | A message says the restart was ordered. The user is shown when the message names one |
| Cold start | The device says it started, and no command message arrived for that restart: power loss or fault |

- **One restart, one record.** Messages of one device received within
  **10 minutes** of the time of a record belong to it (`RESTART_WINDOW` in
  `backend/app/services/device_restarts.py`). The time of a record is the time,
  in UTC, at which ZeroRadius received the first message of the restart.
- **Limits of the window.** Two real restarts of one device less than 10 minutes
  apart make one record, shown as by command if either was. A device that takes
  more than 10 minutes to start after the command makes two records: the command
  and a cold start.
- **NAS matching.** The source address is compared with the NAS `nasname` and
  then with its management address. A NAS defined as a CIDR range is matched
  only by its management address.
- **Unregistered addresses** are recorded too, with the address as their name,
  and shown as *Unregistered*. Their cold starts raise a notification as well.
  Syslog is not authenticated: any host that can reach the collector can report
  a restart.
- **Stored name.** A record keeps the NAS name and address. Deleting the NAS
  keeps its history.

## Notifications

Each cold start raises one warning notification (source `device_restarts`)
asking to investigate the cause. There is no limit per device: one that keeps
restarting is notified every time, because it can be a real fault. No email is sent and no ticket is opened.

If the command message arrives later, inside the window, the record changes to
*By command* and the notification is rewritten in place: level `info`, title
`Restart by command: <NAS>`. It is not deleted or duplicated, and it keeps its
read state: if someone already marked it as read, it stays read.

## Recognized messages

Except where the source says *seen on a device*, **the messages below are not
verified on a device.**
The text is matched against the syslog program and message. Check the log of
your own devices and firmware, and that they forward these messages by syslog.

### Cisco IOS / IOS-XE

| Message | Type | Source |
|---|---|---|
| `%SYS-5-RELOAD: Reload requested by <user> ...` or `Reload requested by <user>` | By command, with user (`console` is a line, not a user) | Issue #362; [Cisco Community](https://community.cisco.com/t5/switching/what-is-it-requesting-to-reload-when-you-see-this-sys-5-reload/m-p/1314500) |
| `%SYS-5-RESTART: System restarted` | Start | [ipSpace.net](https://blog.ipspace.net/2008/03/how-do-i-detect-router-restarts/) |
| `%SNMP-5-COLDSTART: ... is undergoing a cold start` | Start | [ipSpace.net](https://blog.ipspace.net/2008/03/how-do-i-detect-router-restarts/); trap described in [Cisco 40360](https://www.cisco.com/c/en/us/support/docs/ip/simple-network-management-protocol-snmp/40360-SNMPcoldStartTraps.html) |

A scheduled reload (`%SYS-5-SCHEDULED_RELOAD`) is not a restart yet, and an
SNMP warm start is not a restart. Cisco NX-OS messages are not recognized.

### Aruba (ArubaOS-Switch / ProVision)

| Message | Type | Source |
|---|---|---|
| `Operator cold reboot from <line> session`, `Operator warm reload ...` | By command, no user | [HPE Community](https://community.hpe.com/t5/aruba-provision-based/procurve-2510g-48-crashing-at-boot/td-p/5984293) (read through a search excerpt) |
| `System went down ...` | Start | [ArubaOS 2530 event log guide, third-party copy](https://manualzz.com/doc/o/2c9ffg/aruba-2530-switch-installation-guide-using-the-event-log-for-troubleshooting-switch-problems) (search excerpt) |
| `System reboot due to Power Failure` | Start | [HPE Community](https://community.hpe.com/t5/hpe-aruba-networking-provision/hp-aruba-2920-keeps-rebooting/m-p/7042807) (search excerpt) |

**ArubaOS-CX restarts are not recognized:** no syslog message text for them was
found in the sources that could be read.

### MikroTik RouterOS

| Message (topics, then text) | Type | Source |
|---|---|---|
| `system,info router rebooted by <source>:<user>@<address>/...` | By command, with user | Third party: [mikroscope pull request 80](https://github.com/jmrplens/mikroscope/pull/80) |
| `system,info router rebooted` | Start | [MikroTik Log documentation](https://help.mikrotik.com/docs/spaces/ROS/pages/328094/Log) |
| `system,error,critical router was rebooted without proper shutdown ...` | Start | [MikroTik forum](https://forum.mikrotik.com/t/v-7-14-3-7-15rc3-7-15rc4-router-was-rebooted-without-proper-shutdown-probably-kernel-failure/176354) |
| `system,info System rebooted because of ... watchdog ...` | Start | [MikroTik Watchdog documentation](https://manual.mikrotik.com/docs/diagnostics-monitoring-and-troubleshooting/watchdog/) |

The device must send the `system` topic, including `critical`, to syslog.

### Moxa

| Message | Type | Source |
|---|---|---|
| `Cold start`, `System Cold Start` | Start | [EDS-408A manual, third-party copy](https://auto.manualsonline.com/manuals/mfg/moxa_technologies/eds408a.html?p=71); [NPort 5000 manual](https://www.moxa.com/getmedia/6fab69f4-4522-469e-bac4-234ab63a1ebf/moxa-nport-5000-series-manual-v5.3.pdf) |
| `Warm start`, `System Warm Start` | By command, no user | Same manuals |
| `Warm start by Firmware Upgrade`, `Warm start by System Restart` | By command, no user | Seen on a device |

A warm start is a restart without loss of power, for example after a settings
change. It is not a cold start and raises no notification. The manuals name the
events but do not show the syslog line, so the text must end with these words, or
with `by <cause>` after a warm start. `Cold start` was seen on a device too.

### Cambium

| Message | Type | Source |
|---|---|---|
| `Reboot from Webpage` (PMP / PTP event log) | By command, no user | [Cambium Community](https://community.cambiumnetworks.com/t/event-message-file-httpd-c-line-5057-reboot-from-webpage/34507) |
| `System Reset Exception ...` (PMP / PTP event log) | Start | Same article |
| `SYSTEM STARTUP` (PMP 450 event log) | Start | [Cambium Community](https://community.cambiumnetworks.com/t/new-450i-system-reset-exception-special-reset-code/63832) (search excerpt) |
| `event; sys_reboot; System Reboot, reason=<reason>;` and `event; cold_start; ...` (PTP 700) | Start | Seen on a device, with the reason `Registration Timeout` |
| `Administrator initiated system reboot` (cnPilot) | By command, no user | [cnPilot syslog list](https://community.cambiumnetworks.com/t/list-of-syslogs-supported-on-cnpilot-aps/51363) |
| `System rebooted due to watchdog reset` (cnPilot) | Start | Same list |
| `Restarting system, free memory ... lower than threshold` (cnPilot) | Start | Same list |

**ePMP restarts are not recognized:** no message was found. The PMP / PTP lines
come from the device event log; whether a firmware forwards them by syslog was
not confirmed.

## Where restarts cannot be told apart

| Vendor | Limit |
|---|---|
| All | Syslog can lose messages, and a device may not get the command message out before it goes down. That restart is then reported as a cold start |
| Cisco | The start messages are the same after a reload and after a power loss: only the reload message tells them apart. A crash is also a cold start |
| Aruba | ArubaOS-Switch names no user. ArubaOS-CX is not detected |
| MikroTik | A restart logged only as `router rebooted`, with no `by`, is a cold start even if someone ordered it |
| Moxa | No user. A warm start is shown as by command although the message does not say who or what caused it |
| Cambium | No user. A PMP / PTP logs `System Reset Exception` after any reset: without the `Reboot from Webpage` line, or after a reboot ordered some other way, it is a cold start. A PTP 700 gives a reason, kept in the message, but every restart is a cold start: the text of a reboot ordered by a person was not seen. ePMP is not detected |

## API

All routes need a signed-in panel user, of any role.

| Method | Path | Notes |
|---|---|---|
| `GET` | `/device-restarts` | Newest first. Filters: `start_date`, `end_date`, `nas` (part of the name or address), `user` (part of the user name), `type` (`command` / `cold_start`). Pages: `skip`, `limit` (default 50, at most 200). Returns `{items, total}` |
| `GET` | `/device-restarts/report` | `period=week` (Monday 00:00 UTC) or `month` (UTC), `periods` (default 12, at most 53), current first. Each period has `total`, `by_type`, `by_user` (null name: no user) and `by_nas` |
| `GET` | `/device-restarts/export` | CSV with the list filters, at most `SYSLOG_EXPORT_MAX_ROWS` rows (default 50000), with `X-Export-Truncated` and `X-Export-Row-Count`. Cells that a spreadsheet would read as a formula are prefixed with `'` |
