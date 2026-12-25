# Compliance

Module `compliance` (#273): a golden configuration per NAS category and the
devices that drift from it. It is optional, off by default, and requires
**Config backup**. It only reads stored backups; it never connects to a device.

The page is **Compliance** in the menu, for admins, superadmins and auditors:

- **Devices**: every NAS with rules, the ones that do not comply first, with each
  broken rule and since when. Select a status to filter by it.
- **Rules**: the rules of every category; admins add, edit and delete them.

## 1. Golden configuration

The golden configuration of a category is a list of rules. A rule is one line
that the configuration **must have** (`present`) or **must not have**
(`absent`):

| Match | Compares | Example |
|---|---|---|
| `line` | The whole line, exactly | `ntp server 192.0.2.1` |
| `pattern` | The whole line, where `*` is any text (also none) | `ntp server *`, `*telnet*` |

- Indentation is ignored; upper and lower case are not.
- Only `*` is special. There are no regular expressions.
- A rule can be limited to one Oxidized model (`ios`, `routeros`, ...), for
  categories that mix devices with different syntax.
- A disabled rule is kept and not checked.
- A rule looks at single lines, without their section: `shutdown` matches in
  any interface.
- Passwords, keys and communities cannot be checked: Oxidized hides them
  before storing the backup ([config-backup.md](config-backup.md)).

Admins write rules, and every change is audited. Auditors read them. Deleting a
NAS category deletes its rules.

## 2. Drift report

A worker on the primary checks every minute which devices need it: a new
configuration was stored, a rule changed, or the NAS moved to another category.
The others are not read again.

| Status | Meaning |
|---|---|
| `drift` | The last backup breaks at least one rule without an exception |
| `outdated` | It breaks no rule, but the backup is older than 24 h |
| `no_data` | No configuration stored, or backups are off for the NAS |
| `pending` | Not checked yet with the current rules, or Oxidized is not running |
| `compliant` | A recent backup follows every rule |

Only NAS with at least one enabled rule are listed.

**Notifications.** Each device that stops complying adds its own warning to the
bell, and another one when it breaks one more rule. The same broken rules are
not notified again until the device complies. A new rule can therefore add one
warning per device: check **Devices** after adding it.

**Weekly report.** The counts are stored once per day; each week (Monday, UTC)
shows its last ones. The share is of all the devices with rules, so a
device without a recent backup lowers it.

## 3. Exceptions

An admin can accept that a device breaks a rule: **Accept** next to the broken
rule, with a reason and an end date. The rule stays listed as accepted, but it
does not count for the status, the notifications or the weekly report.

- It covers one rule on one device.
- When it ends, the device does not comply again, with a new warning in the bell
  unless other broken rules of the device were already notified.
- It ends before its date when an admin ends it, or when the rule changes what it
  asks for (category, model or line). A new name does not end it.
- Setting and ending an exception is audited.

---

Back to the [NetDevOps guide](README.md).
