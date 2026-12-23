# Change control

> **Status:** in progress (#272). Records and reconciliation are available in the API; the page, the weekly report and the alerts are pending.

Module `change_control`: reconcile every configuration commit with a change
record. It requires **Config backup**, which stores the commits.

## 1. Change records

| Field | Content |
|---|---|
| Type | `standard`, `normal` or `emergency` |
| NAS | One or more registered NAS |
| Reason | Why the change is made |
| Window | Start and end of the change |
| Ticket | Optional reference in an external ticket system |
| Author | The admin who created the record |

- Admins and superadmins create and cancel records; auditors only read them.
- A standard or normal change is recorded before it starts, with a margin of
  5 minutes. An **emergency** can be recorded afterwards and is marked **late**.
- A record is never edited or deleted, so moving a window cannot change past
  results. To correct one, cancel it and create another. Every action is
  written to the audit log.

## 2. Reconciliation

Each configuration change stored by Oxidized is linked to a record of its NAS
whose window covers **the time of the change**, not the time of the backup: a
change made inside the window can be stored after it closes.

| Time of the change | When | It matches if |
|---|---|---|
| `syslog` | The NAS reported the change ([config-backup.md](config-backup.md#4-backups-on-configuration-change)) | Every reported change is inside the window |
| `interval` | No message from the NAS | The window overlaps the time between the previous successful backup and this one |

- If several records match, the one whose window started last is used.
- A commit with no match is **unregistered**. Creating a record that covers it
  links it; an admin can also link it by hand to a record that includes the
  NAS, whatever its window.
- Cancelling a record releases its commits: another record that covers them
  takes them, or they become unregistered.
- The first configuration of a NAS is its baseline and is not a change.
- Commits are recorded only while the module is enabled; earlier ones are not
  added.
- Changes in secrets make no commit, because they are removed before the
  configuration is stored.

## 3. Reports and alerts

_Pending (#272)._ Weekly share of changes with a record, and notifications of
unregistered changes.

---

Back to the [NetDevOps guide](README.md).
