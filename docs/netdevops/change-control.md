# Change control

> **Status:** documented (#272).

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

### Who made a change

Each stored change keeps its author, shown on this page and in the
[configuration history](config-backup.md#5-history-diffs-and-notifications):

| Author | The user in the change message |
|---|---|
| **Automatic** | A service account (group `zr-service-accounts`). Changes made by the automation engine log in with one |
| **AI assistant** and the user name | A RADIUS user marked as [AI assistant](../modules/radius-users.md#4-ai-assistants-395) (group `zr-ai-assistants`). The author filter has its own option; **User** does not include it |
| The user name | Any other RADIUS user (one with an entry in `radcheck`) |
| **Local account** | Not in RADIUS |
| **Unknown** | None: the device reported no user, or sent no message |

- The user is read only from Cisco IOS / NX-OS and MikroTik change messages.
  Who was logged in at the time is never used to guess it.
- User names are compared without case, like the database does.
- A commit with changes by several users shows each author once.
- The author is stored with the commit, so removing or changing an account later
  does not change it. Commits stored before this feature have none (**—**) and
  match no author filter.

## 3. Checkpoints

A checkpoint is the configuration version a NAS has at one moment of the change.
Each NAS of a record has one **before** and one **after**. With both, the page
links to the diff between them, or says **No changes**.

1. Create the record, open **Checkpoints** and select **Take all before**.
2. Wait for the result of every NAS, then make the change.
3. Select **Take all after** and open the diff.

- Taking one backs up the NAS at that moment, like **Back up now**, and keeps the
  current version even when the configuration did not change.
- Only a backup that **started after the request** counts. If the NAS was
  already being backed up, that run is ignored and another one is requested.
- A failed backup is not a checkpoint: it shows the error and can be tried again.
  So does a NAS with Backup off or without a credential profile.
- A result that has not arrived after 5 minutes can be asked for again.
- The checkpoint before the change cannot be replaced once taken; the one after
  can. A before taken more than 5 minutes into the window is marked **late**.
- A record with a NAS that has no checkpoint before is marked **Without
  checkpoint**. It is a warning: nothing is blocked. Records created before
  this feature also show it.
- Changes in secrets do not appear in the diff, because they are removed before
  the configuration is stored.

## 4. The Change Control page

| Tab | Content |
|---|---|
| Unregistered changes | Configuration changes with no record. **Link** assigns one to an active record of that NAS; **History** opens its versions |
| Change records | Every record with its state (scheduled, in progress, ended, cancelled) and its number of commits. **Checkpoints** opens the versions before and after; **Cancel** asks for confirmation |
| All changes | Registered and unregistered |

The two change tabs can be filtered by **Author**: **Automatic**, **User** (a
RADIUS user) or **AI assistant**. A commit with several appears in each.

**New change** creates a record. Dates are typed in the browser's local time and
stored in UTC. Auditors see the page without these actions.

## 5. Report and alerts

- **Changes with a record per week** shows the last 12 weeks against the target
  of at least 90%. A change belongs to the week in which it was stored; weeks
  start on Monday at 00:00 UTC. A week without changes has no share.
- The report uses the current links: recording a late emergency or linking a
  change by hand raises the share of its week.
- An unregistered change adds the warning **Change without a record: `<NAS>`** to
  the notification bell, once per commit. It is not withdrawn if the change is
  registered later.

---

Back to the [NetDevOps guide](README.md).
