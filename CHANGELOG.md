# Changelog

All notable changes to ZeroRadius are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

> **Note:** every pull request adds its entry under *Unreleased*. Releases move
> that section into a version heading; see [`docs/releasing.md`](docs/releasing.md).

---

## [Unreleased]

### Added

- **Compliance metrics** (#281). `/metrics` reports which devices break a rule and the
  devices by compliance status, while the **Compliance** module is on. The monitoring
  stack has a `DeviceNotCompliant` alert per device and three new panels in the
  **NetDevOps** dashboard.

  **Upgrade effects:** no migration. Update `monitoring/` on its host and run
  `docker compose restart prometheus`. Devices that already do not comply alert then.

---

## [v1.30.0] - 2026-12-25

The optional **Compliance** module compares the last backup of each device with the
rules of its NAS category and reports the ones that break them.

> **Before enabling Compliance:**
>
> - **Update the replicas first**, so every node has the page and its API.
> - **Start with few rules.** Every device that breaks a rule adds its own warning to
>   the bell, so one new rule can add as many warnings as devices in its category.
>
> **Upgrade note:** migration `i0123fa` (five tables, additive) and no new settings. The
> backend and the panel are rebuilt. The module stays off until an admin enables it.
> Primary first, then replicas: `scripts/deploy/deploy.sh v1.30.0`, with
> `DEPLOY_COMPOSE` as in your last deploy. A replica on v1.26.0 or later can go
> straight to v1.30.0.
>
> Rollback: automatic by the script, or the `rollback-v<previous>` images after
> `alembic downgrade h0123f9`, which deletes the compliance rules and results.

### Added

- **Compliance** (#273). With the optional **Compliance** module on, the last backup of
  each NAS is compared with the rules of its category: lines that must or must not exist,
  exact or with `*`. Devices are never contacted. The new **Compliance** page lists the
  devices that do not comply with the rules they break, the rules, and the weekly share
  of devices that comply; auditors can read it. Each device that breaks a rule adds its
  own warning to the bell. An admin can accept a deviation on one device, with a reason
  and an end date.

  **Upgrade effects:** migration `i0123fa` (five tables, additive). The module is off by
  default and can be enabled only while **Config backup** is on.

---

## [v1.29.0] - 2026-12-25

Logins and changes of AI assistant accounts are shown apart from people, and the
monitoring stack reports the state of the NetDevOps modules.

> **Before updating:**
>
> - **Update the replicas before marking accounts as AI assistants.** An older version
>   cannot show the configuration changes stored with that author.
> - **New alerts start with what is already failing.** Once `monitoring/` is updated, each
>   device without a backup in 24 h, or with a failed credential rotation, alerts.
>
> **Upgrade note:** no migrations and no new settings. The backend and the panel are
> rebuilt. Primary first, then replicas: `scripts/deploy/deploy.sh v1.29.0`, with
> `DEPLOY_COMPOSE` as in your last deploy. If you use the monitoring stack, then update
> `monitoring/` on its host and run `docker compose restart prometheus`.
>
> Rollback: automatic by the script, or the `rollback-v<previous>` images. After changes
> were stored with an AI assistant author, the previous version cannot show the pages
> that list them.

### Added

- **AI assistant accounts** (#395). An admin can mark a RADIUS user in **Users**.
  Its logins are listed in a new **AI Assistants** tab of System Audit instead of
  **RADIUS Access** (`GET /audit/access?accounts=ai`), and its new configuration
  changes show as **AI assistant** in the configuration history and Change
  Control. The mark gives no permission and hides no alert.

  **Upgrade effects:** no migration. The name `zr-ai-assistants` is now reserved
  (a macro with that name would be read as the mark). Update the replicas too before
  marking accounts: an older version cannot show the configuration changes stored
  with an AI assistant author, so the same applies to a rollback.

- **NetDevOps metrics, dashboard and alerts** (#281). `/api/metrics` on the primary reports
  devices without a backup in 24 h, failing backups, credential rotation results and age,
  automation runs, change records and SSH host keys waiting for approval, for the modules
  that are on. New Grafana dashboard **NetDevOps** and alerts `DeviceBackupStale`,
  `CredentialRotationFailed` and `NetDevOpsMetricsFailed`. To load the new rules, update
  `monitoring/` on the monitoring host and run `docker compose restart prometheus`; devices
  that are already in one of those states alert right away.

---

## [v1.28.0] - 2026-12-25

ZeroRadius checks the SSH host key of each device before it sends credentials, and
retries the backup requested after a configuration change.

> **Before updating:**
>
> - **The first key is trusted.** The key each device offers on its first connection
>   after the update is stored as the good one.
> - **A replaced or reset device needs an approval.** Its backups and automation stop,
>   with one notification, until an admin accepts the new key in **Device Access → SSH
>   host keys**.
> - **Set `DEPLOY_COMPOSE` as in your last deploy.** From v1.27.0 on, `deploy.sh` stops
>   when the compose files differ from those of the running stack.
>
> **Upgrade note:** migration `h0123f9` (table `nas_ssh_host_keys`, additive). The
> backend, the panel and the `ansible` image are rebuilt, and the Oxidized container is
> recreated. Primary first, then replicas: `scripts/deploy/deploy.sh v1.28.0`. A
> replica on v1.26.0 or v1.27.0 can go straight to v1.28.0.
>
> Rollback: automatic by the script, or the `rollback-v<previous>` images after
> `alembic downgrade g0123f8`, which deletes the stored keys.

### Security

- **SSH host keys of the devices are checked** by automation and config backups
  (#389). The first key of each device is stored and trusted; if it changes, no
  credentials are sent, one notification is raised and an admin accepts the new
  key, one device or many, in **Device Access → SSH host keys**.

  **Upgrade effects:** migration `h0123f9` (table `nas_ssh_host_keys`, additive).
  Rebuild the `ansible` image and recreate the Oxidized container with the new
  `docker-compose.yml`; a runner image older than the backend refuses to run.
  The key each device offers on its first connection after the update is the
  one trusted. A device that was replaced before that is not detected.

### Changed

- A backup requested for a configuration change that cannot reach the device is
  requested again 2, 5 and 15 minutes after the failure, for every vendor (#329).
  Authentication failures and unknown errors are not retried.

---

## [v1.27.0] - 2026-12-24

A report of device restarts, the author of each configuration change, backups of Moxa
switches right after a change, and a safer `deploy.sh`.

> **Before updating:**
>
> - **Set `DEPLOY_COMPOSE` as in your last deploy.** This update still runs the
>   `deploy.sh` of the installed version, which does not compare the compose files.
>   The new check protects the next one.
> - **Cold starts are notified every time**, with no limit per device. A device that
>   keeps restarting raises one notification per restart.
>
> **Upgrade note:** migrations `f0123f7` (column `config_commits.authors`) and
> `g0123f8` (table `device_restarts`). The backend, the panel and `radius-server` are
> rebuilt. Primary first, then replicas: `scripts/deploy/deploy.sh v1.27.0`. Restarts
> and authors are recorded from the update on; earlier ones are not filled in.
>
> Rollback: automatic by the script, or the `rollback-v<previous>` images after
> `alembic downgrade e0123f6`, which deletes the recorded restarts and authors.

### Added

- **Device Restarts** page: restarts detected in syslog as they arrive, by
  command (with the user when the device names one) or cold start, with weekly
  and monthly totals by user, NAS and type, filters and CSV export, for every
  panel role. Each cold start raises a notification. Vendor messages and their
  limits are in [`docs/device-restarts.md`](docs/device-restarts.md), which says
  which ones were seen on a device. Migration `g0123f8` adds the `device_restarts` table
  (#362).
- The configuration history and Change Control show who made each change:
  **Automatic** (a service account), the RADIUS user, **Local account** or
  **Unknown**. Change Control can be filtered by automatic or user changes.
  Migration `f0123f7` adds the column `config_commits.authors`; changes stored
  before are not backfilled. (#359)
- **Moxa switches are backed up after a configuration change** (#329). A syslog
  message `Configuration change activated`, with or without the `by [...]` suffix,
  requests a backup about a minute later and is listed in the version history, so
  a change made in the web interface or over SSH no longer waits for the next
  scheduled run. The switch must send its syslog to ZeroRadius with
  configuration-change events included. The message was observed on EDS-G516E
  V6.4 and V6.7; other versions were not verified, and the same firmware on all
  switches is recommended.

### Fixed

- **`deploy.sh` stops before recreating services with other compose files (#384).**
  Before changing anything, also in `--dry-run`, it compares the compose files of
  its command with those of the running containers. When they differ it stops and
  prints both lists and the `DEPLOY_COMPOSE` value to use;
  `DEPLOY_ALLOW_COMPOSE_CHANGE=1` deploys a deliberate change. When the containers
  have different lists, an explicit `DEPLOY_COMPOSE` that matches one of them
  continues with a warning. The replica update
  agent makes the same check and refuses the order. After a rollback the health
  gate runs again: if a check still fails, the result is
  `RESULT: rolled_back_unhealthy` (exit 1) and names it, instead of `rolled_back`.

---

## [v1.26.0] - 2026-12-24

Dictionary changes made in the panel reach every RADIUS node, and Cisco IOS backups
no longer fail when the switch has a one-line banner.

> **Before updating:** if you edited or deleted a **shipped** dictionary (Cisco,
> MikroTik or Cambium 450) in the panel, restore the file with Git and repeat the
> change in the panel after the update. Uploaded dictionaries need nothing: they are
> stored in the database at the first start of the backend.
>
> **Upgrade note:** migration `e0123f6` adds the table `radius_dictionaries` and the
> column `node_heartbeats.dictionary_report`. `radius-server` is rebuilt and
> recreated on every node, with the new volume `radius_dictionaries`, and
> `radius-oxidized` is recreated on the primary to load the new `ios` model. Primary
> first, then replicas: `scripts/deploy/deploy.sh v1.26.0`.
>
> Rollback: automatic by the script, or the `rollback-v<previous>` images after
> `alembic downgrade d0123f5`, which deletes the dictionary changes stored in the
> database. Uploaded dictionaries stay as files on the primary; changes to shipped
> ones are lost.

### Added

- **A dictionary change reaches every node** (#378). Uploading, editing, renaming or
  deleting a dictionary in the panel is replicated, and every RADIUS node applies it
  by itself. Before, only the primary changed, and a replica without the dictionary
  rejected the users whose reply needed it. Replicas restart after the primary and
  not together.
- **A dictionary that does not load no longer stops RADIUS** (#378). The node keeps
  the previous ones, and the **Nodes** page shows it. The page also shows a node
  whose dictionaries differ from the primary.

### Changed

- **Dictionary changes no longer modify files tracked by Git** (#378). Editing a
  shipped dictionary in the panel blocked `deploy.sh` and the update agent.
- **Names of new dictionaries** (#378): letters, digits, `.`, `-` and `_`, up to 200
  characters and not starting with `.`.

### Fixed

- **Config backup of Cisco IOS switches with a one-line banner:** when the banner
  does not end in a line break, the prompt arrives on the same line and Oxidized
  did not recognize it. The backup only worked on some attempts, and failed when
  every retry did. ZeroRadius now ships its own `ios` model, which handles it over
  SSH. `radius-oxidized` is recreated to load it (#381).
- **Config backup errors:** a prompt that is not recognized no longer looks like a
  login failure. The error says that the login worked and shows the end of the
  text the device sent (#381).
- **RADIUS protocol tests run again:** two seeds wrote to a table renamed long ago, the basic users had no seed, and one test sent an old NAS address. Only the tests change. A unit test in CI now checks that the seeds match the schema.

---

## [v1.25.0] - 2026-12-24

Complete, encrypted backups of Cambium ePMP radios, bandwidth limits that work on
Cambium PMP 450, and a warning when a service account is used outside a job.

> **Before updating:**
>
> - **Bandwidth limits on PMP 450 subscriber modules:** review the groups that
>   have them. Limits that did not work until now start to apply.
> - **Other Cambium dictionaries:** if you uploaded one that defines
>   `Cambium-Canopy-*` attributes, delete it. With a different number for the same
>   name, `radius-server` may not start.
>
> **Upgrade note:** migration `d0123f5` adds the table `config_originals`.
> `radius-oxidized` is recreated to load the new ePMP model, and `radius-server` on
> every node, which also loads the corrected dictionary. Primary first, then
> replicas: `scripts/deploy/deploy.sh v1.25.0`. The first backup of each ePMP radio
> makes one commit with its whole file changed.
>
> Rollback: automatic by the script, or the `rollback-v<previous>` images after
> `alembic downgrade c0123f4`, which deletes the encrypted originals. If you
> already set a NAS to the protocol `https`, change it to `ssh` first: the previous
> version does not know it, and the backups of every NAS would stop.

### Added

- **Warning when a service account is used outside a job** ([#358](https://github.com/alexandervazquez98/ZeroRadius/issues/358)): when an account of the group `zr-service-accounts` enters a device with no config backup or automation run working on it, the notification bell shows the account, the device, the time and the source address if the device sent it. It only warns: no login is rejected.
- **Encrypted originals of Cambium ePMP radios** ([#370](https://github.com/alexandervazquez98/ZeroRadius/issues/370)): the configuration is also kept as the radio exported it, encrypted with the vault key, to restore it. The last 10 versions per NAS are kept. Admins and superadmins download one from the configuration history with a reason, which is audited. They are encrypted again when the vault key is replaced. Migration `d0123f5` adds one table.
- **Backups of Cambium ePMP radios over HTTPS** ([#370](https://github.com/alexandervazquez98/ZeroRadius/issues/370)): NAS management has the protocol `https` for the model `cambiumepmp`, which exports the configuration from the web interface. It is the way to use a RADIUS account: the radio does not accept one over SSH.

### Fixed

- **Numbers of the Cambium PMP 450 RADIUS attributes** ([#373](https://github.com/alexandervazquez98/ZeroRadius/issues/373)): 11 attributes of the dictionary had the number of another setting, so a bandwidth limit reached the subscriber module as a VLAN setting, such as the management VLAN. They now have the numbers of the manufacturer's guide. Administrator logins were not affected.
- **Users with a bandwidth profile were rejected** ([#373](https://github.com/alexandervazquez98/ZeroRadius/issues/373)): the profiles use the names `Cambium-Canopy-*`, which the dictionary did not define. It now defines both names, so stored groups with either one work.

### Security

- **Secrets of Cambium ePMP radios are removed from the Git backups** ([#370](https://github.com/alexandervazquez98/ZeroRadius/issues/370)): the Oxidized model used until now stored them. Versions stored before still hold them: change those passwords, keys and communities on the radios. See [Cambium ePMP](docs/netdevops/config-backup.md#cambium-epmp).

---

## [v1.24.0] - 2026-12-24

Back up a NAS on demand, and keep the configuration each NAS had before and after
a change, with a link to the diff.

> **Upgrade note:** migration `c0123f4` adds the table `change_checkpoints`.
> `radius-oxidized` is recreated to use the new report script; if it was not (the
> `netdevops` profile is not in `.env`), checkpoints fail with a message that asks
> to restart it. `radius-server` is recreated on every node because its image
> carries the version. Primary first, then replicas:
> `scripts/deploy/deploy.sh v1.24.0`. Existing change records show **Without
> checkpoint**; nothing is blocked. Rollback: automatic by the script, or the
> `rollback-v<previous>` images after `alembic downgrade a0123f2`, which deletes
> the checkpoints.

### Added

- **Back up a NAS on demand** ([#357](https://github.com/alexandervazquez98/ZeroRadius/issues/357)): admins and superadmins can select **Back up now** on the Config Backup page. The row shows the request until its result arrives. Each request is audited.
- **Checkpoints before and after a change** ([#357](https://github.com/alexandervazquez98/ZeroRadius/issues/357)): a change record keeps the configuration version each NAS had before and after the change, even when it did not change, and links to the diff. Only a backup started after the request counts. A record without a checkpoint before is marked **Without checkpoint**; nothing is blocked. Migration `c0123f4` adds one table, and `radius-oxidized` is recreated by the update.

---

## [v1.23.0] - 2026-12-23

Change control: every configuration change is matched with its change record, and
the ones without a record are listed, notified and counted per week.

> **Upgrade note:** migration `a0123f2` adds three tables and one nullable column
> to `nas_backup_status`. The FreeRADIUS image changes: `radius-server` is
> recreated on every node. Primary first, then replicas:
> `scripts/deploy/deploy.sh v1.23.0`. **Change control** is off after the update;
> it counts the changes stored from the moment a superadmin enables it on
> **Modules**. Rollback: automatic by the script, or the `rollback-v<previous>`
> images after `alembic downgrade z0123f1`, which deletes the change records.

### Added

- **Change Control page** ([#272](https://github.com/alexandervazquez98/ZeroRadius/issues/272)): create and cancel change records, see the configuration changes without a record and link them by hand, and follow the weekly share of changes with a record against the 90% target. Each change without a record also adds a warning to the notification bell. Auditors have read access.
- **Change records in the API** ([#272](https://github.com/alexandervazquez98/ZeroRadius/issues/272)): with the **Change control** module on, each configuration change stored by Config Backup is linked to the change record of its NAS that covers the time of the change; the rest are listed as unregistered. Migration `a0123f2` adds three tables and one nullable column to `nas_backup_status`.

### Changed

- **Change control requires Config backup** ([#272](https://github.com/alexandervazquez98/ZeroRadius/issues/272)): the module can be enabled only while Config backup is on.
- **Empty passwords are shown apart from failed logins** ([#334](https://github.com/alexandervazquez98/ZeroRadius/issues/334)): MikroTik devices send an empty password before the real one on each SSH login. It is still rejected, but System Audit shows **Empty password** instead of a failed login nobody caused. A wrong password stays a rejection. The Grafana reject rate still counts both.

### Fixed

- **Session renewal no longer misses activity in the millisecond the page opens** ([#349](https://github.com/alexandervazquez98/ZeroRadius/issues/349)): it made the session tests fail at random in CI. The effect in the panel was negligible.

---

## [v1.22.0] - 2026-12-23

System Audit finds any record by any field, service account logins have their
own tab, and Config Backup marks the NAS with a new configuration.

> **Upgrade note:** migration `z0123f1` adds four nullable columns to
> `nas_backup_status`. Primary first, then replicas:
> `scripts/deploy/deploy.sh v1.22.0`. After the update, check in **Users** that
> the account of the configuration backups has **Allow as service account**, or
> its logins stay among those of people. Rollback: automatic by the script, or
> the `rollback-v<previous>` images after `alembic downgrade y0123f0`.

### Added

- **New configurations stand out in Config Backup** ([#342](https://github.com/alexandervazquez98/ZeroRadius/issues/342)): a NAS whose configuration changed has a green glow around its row and a **New** label with the time. It stays until someone selects **ACK** or reads that version, and then turns off for everyone.
- **Service account logins in their own tab** ([#344](https://github.com/alexandervazquez98/ZeroRadius/issues/344)): in **System Audit**, the RADIUS logins of service accounts are listed in **Service accounts** and no longer push the logins of people off the first pages. Every login is still recorded as before.
- **System Audit search by any field** ([#343](https://github.com/alexandervazquez98/ZeroRadius/issues/343)): the search box finds part of any field in the three tabs, including the previous and new values of an admin action, and combines with a date range. The NAS IP filter accepts part of the address, also in the API (`nas_ip` was an exact match).

### Security

- **Password attributes of macros and reply attributes are hidden in the audit log** ([#343](https://github.com/alexandervazquez98/ZeroRadius/issues/343)): their value is now stored as `***`, as it already was for users. Entries recorded before are not changed.

---

## [v1.21.0] - 2026-12-23

The primary keeps an encrypted copy of its settings, certificates and
configuration history in the database, so a lost primary can be replaced.

> **Upgrade note:** migration `y0123f0` adds three tables. Recreates the backup
> container. After the update, create the **recovery key** in **Nodes** as
> superadmin and store it outside the servers: until then nothing is copied and
> the panel warns. Primary: `scripts/deploy/deploy.sh v1.21.0`. Rollback:
> automatic by the script, or the `rollback-v<previous>` images after
> `alembic downgrade x0123e9`.

### Added

- **Encrypted copy of the server files** ([#335](https://github.com/alexandervazquez98/ZeroRadius/issues/335)): the primary keeps in the database an encrypted copy of what a database backup does not hold: `.env` (with the key of the stored device credentials), certificates, local overrides and the configuration history. Replication and the backups of every node carry it. A superadmin creates the recovery key in **Nodes**; it is shown once and is the only way to open the copy. `scripts/backup/restore-files.sh` recovers the files on a promoted replica or on a new server.

---

## [v1.20.1] - 2026-12-23

The backup service no longer spends minutes checking a large binlog archive.

> **Upgrade note:** no database migration and no new setting. Recreates the backup
> container; the other services only change their version. Primary:
> `scripts/deploy/deploy.sh v1.20.1`. Rollback: automatic by the script, or the
> `rollback-v<previous>` images.

### Fixed

- **Each binlog copy read every archived binlog** ([#335](https://github.com/alexandervazquez98/ZeroRadius/issues/335)) to check that they belong to the same sequence, which took minutes on a large archive. It now reads the newest one.

---

## [v1.20.0] - 2026-12-23

A replica can keep its own backups, so losing the primary no longer means losing them too.

> **Upgrade note:** migration `x0123e9` adds one nullable column. Rebuilds backend,
> frontend and radius, and recreates the backup container. Update the primary first
> (`scripts/deploy/deploy.sh v1.20.0`), then the replicas. Rollback: automatic by the
> script, or the `rollback-v<previous>` images. To turn on backups on a replica, check its
> free disk space and follow "Backups on a replica" in `docs/backup-runbook.md`.

### Added

- **A replica can take its own backups** ([#335](https://github.com/alexandervazquez98/ZeroRadius/issues/335)), from its local database to its own disk, so losing the primary does not lose them too. Off by default: `COMPOSE_PROFILES=replica-backup` in the replica's `.env`. The Nodes page shows the last backup, binlog copy and free space of every node, with a notification when a node's backup fails, is late, holds old data or runs out of space. New nullable column `node_heartbeats.backup_report`.

### Changed

- **A full backup does not start without room for it** ([#335](https://github.com/alexandervazquez98/ZeroRadius/issues/335)): it fails with `not enough free space` instead of filling a disk the database may share.
- **`restore.sh` refuses on a replica that was not promoted** ([#335](https://github.com/alexandervazquez98/ZeroRadius/issues/335)): the restored database could not go on replicating.

### Fixed

- **Restoring on a promoted replica left it read-only** ([#335](https://github.com/alexandervazquez98/ZeroRadius/issues/335)) when its containers had not been recreated yet: the restore deleted the promotion marker.
- **A replica with `COMPOSE_PROFILES=netdevops` did not start** ([#335](https://github.com/alexandervazquez98/ZeroRadius/issues/335)): the modules of the primary were enabled without its backend. They now stay off on a replica.
- **Backups taken after a reseed no longer mix with the earlier ones** ([#335](https://github.com/alexandervazquez98/ZeroRadius/issues/335)): the earlier ones move to `before-reseed-<time>` and a new full backup starts.

---

## [v1.19.0] - 2026-12-23

RADIUS macros and their access policies stay in step, and the panel asks before every delete.

> **Upgrade note:** no database migration and no new setting. Rebuilds backend and
> frontend; radius only changes its version. Primary: `scripts/deploy/deploy.sh v1.19.0`
> from the checkout. Rollback: automatic by the script, or the
> `rollback-v<previous>` images. API clients that delete a macro in use must now send
> `confirm` with the token of `GET /groups/usage`. Review in Access Policies the
> entries marked *Macro does not exist*: RADIUS accepts those users without attributes.

### Changed

- **Deleting a RADIUS macro in use asks first** ([#330](https://github.com/alexandervazquez98/ZeroRadius/issues/330)), lists the users who lose access, and deletes their access policies with it. Only a superadmin can do it, as with any access policy; an admin reassigns them first. `DELETE /groups/policy` answers 409 for a macro in use unless `confirm` carries the token of the new `GET /groups/usage`. The macro page also says how many users a change affects and that it applies from their next login.
- **The last attribute of a macro in use cannot be deleted** ([#330](https://github.com/alexandervazquez98/ZeroRadius/issues/330)): the macro would disappear and its users would log in without attributes.
- **Access Policies marks the policies whose macro no longer exists** ([#330](https://github.com/alexandervazquez98/ZeroRadius/issues/330)). Creating a macro with that name is refused until they are reassigned or deleted.
- **Every delete asks first, with the same dialog** ([#330](https://github.com/alexandervazquez98/ZeroRadius/issues/330)). Panel accounts, NAS, NAS categories, macro attributes and the management data of a NAS were deleted on the first click. The changes that reach many things at once ask too: bulk changes in Access Policies and Device Access (listing the new values), disabling a module, disconnecting a session and removing a user from the service accounts.

### Fixed

- **Access policies follow their RADIUS macro** ([#330](https://github.com/alexandervazquez98/ZeroRadius/issues/330)). Deleting a macro left its policies active, so its users logged in without its attributes, and a new macro with the same name was inherited without assigning it. Renaming had the same effect; now the policies move with it, and a name already in use is refused instead of mixing both macros.
- **Editing the operator of a macro attribute is saved** ([#330](https://github.com/alexandervazquez98/ZeroRadius/issues/330)); it was ignored without an error. Editing an attribute can no longer change its type or its macro.
- **A NAS that could not be deleted shows the reason** ([#330](https://github.com/alexandervazquez98/ZeroRadius/issues/330)); the page did not say anything. The same goes for an access policy.

---

## [v1.18.1] - 2026-12-22

Access policies follow their RADIUS user when it is renamed or deleted.

> **Upgrade note:** no database migration and no new setting. Rebuilds backend and
> frontend; radius only changes its version. Primary: `scripts/deploy/deploy.sh v1.18.1`
> from the checkout. Rollback: automatic by the script, or the
> `rollback-v<previous>` images. Review Access Policies for entries of users that no
> longer exist and delete them: this release does not touch them.

### Changed

- **Deleting a RADIUS user asks first** ([#326](https://github.com/alexandervazquez98/ZeroRadius/issues/326)) and says how many access policies it has. A failed edit or delete now shows the reason.
- **The service account list warns** about an account without an active access policy ([#326](https://github.com/alexandervazquez98/ZeroRadius/issues/326)), whose logins RADIUS always rejects.

### Fixed

- **Access policies follow their RADIUS user** ([#326](https://github.com/alexandervazquez98/ZeroRadius/issues/326)). Renaming a user left its policies under the old name, so RADIUS rejected it everywhere; now they move with it. Deleting a user deletes its policies, so a new user with that name does not inherit them. Policies already left behind by earlier renames or deletes are not touched: remove them in Access Policies.

---

## [v1.18.0] - 2026-12-22

Choose devices, service accounts, vendors and models from lists, and find or
assign many devices at once.

> **Upgrade note:** no database migration and no new setting. Rebuilds backend and
> frontend; radius only changes its version. Primary: `scripts/deploy/deploy.sh v1.18.0`
> from the checkout. Rollback: automatic by the script, or the
> `rollback-v<previous>` images.

### Added

- **Choose the service account from a list** ([#321](https://github.com/alexandervazquez98/ZeroRadius/issues/321)). A credential profile that uses a RADIUS user now lists the users allowed as service accounts, and says why one cannot be used, instead of asking for the name.
- **Search on the Config Backup page** ([#322](https://github.com/alexandervazquez98/ZeroRadius/issues/322)). Matches part of any field of a NAS: name, address, category, status, error and commit, and for admins also vendor, model, management IP, protocol, port and credential profile. It covers every page and combines with the filters.
- **Assign vendor, model, credential profile and backup to selected NAS** ([#321](https://github.com/alexandervazquez98/ZeroRadius/issues/321)). Device Access → NAS management has checkboxes and **Select all** for every NAS that matches the filters, on all pages.
- **Category filter, search and Select all in the Automation run form** ([#323](https://github.com/alexandervazquez98/ZeroRadius/issues/323)), and a search box for the runs.

### Changed

- **Vendor and model are chosen from a list** ([#321](https://github.com/alexandervazquez98/ZeroRadius/issues/321)) of supported devices in Device Access, and each vendor offers only its models. *Other…* still accepts any value.
- **The Automation runs name their devices** ([#323](https://github.com/alexandervazquez98/ZeroRadius/issues/323)) instead of showing only how many there were.

---

## [v1.17.0] - 2026-12-22

Shows the stored device configurations in the panel, complete and side by side,
without downloading them.

> **Upgrade note:** no database migration and no new setting. Rebuilds backend and
> frontend; radius only changes its version. Primary: `scripts/deploy/deploy.sh v1.17.0`
> from the checkout. Rollback: automatic by the script, or the
> `rollback-v<previous>` images.

### Added

- **Stored configurations in the panel** ([#318](https://github.com/alexandervazquez98/ZeroRadius/issues/318)). **Config Backup → History** shows any version in the page, with line numbers, search and copy, and **View changes** compares a version with the one before it. The comparison can show only the changes or the full configuration. **View current** on the Config Backup page opens the newest one. Each view is audited as `config_view`.

---

## [v1.16.1] - 2026-12-22

Fixes two problems of the primary deploy script with the optional module containers.

> **Upgrade note:** no database migration. Rebuilds backend, frontend and radius
> (version only). The deploy to this release still runs the script of the
> version installed before it, so both fixes apply from the next deploy on.
> Rollback: automatic by `scripts/deploy/deploy.sh`, or the `rollback-v<previous>` images.

### Fixed

- **Deploy result with a disabled module** ([#313](https://github.com/alexandervazquez98/ZeroRadius/issues/313)). With the `netdevops` profile active, `scripts/deploy/deploy.sh` could report a failure, or roll back a good deploy, because the backend stops the container of a disabled module while the script waits for it. Module containers are now started without waiting for them.
- **Automation runner left on another release** ([#315](https://github.com/alexandervazquez98/ZeroRadius/issues/315)). `scripts/deploy/deploy.sh` did not update `radius-ansible` when `COMPOSE_PROFILES` does not include `netdevops`, and a rollback never restored its image. When the container exists, its image is now built, updated and rolled back with the release. Servers without the container are not affected.

---

## [v1.16.0] - 2026-12-22

NetDevOps phase 3 follow-ups (#263): credential profiles that take the password
from a RADIUS user, search in both Device access tabs, and model suggestions with
a warning for the models that Automation does not support.

> **Upgrade note:** 1 migration (`v0123e7` → `w0123e8`), additive (new column
> `credential_profiles.source`), so replicas on an earlier version keep working
> until they update. No setting is required and existing credential profiles do
> not change. Every image is rebuilt because the version changes. Primary:
> `scripts/deploy/deploy.sh v1.16.0` from the checkout, following
> [docs/upgrade-runbook.md](docs/upgrade-runbook.md). Replicas with the update
> agent: authorize the update on the **Nodes** page once the primary has soaked.
> Before going back to v1.15.1, change the profiles that use a RADIUS user to a
> stored password: v1.15.1 would try an empty one on the devices.

### Added

- **Credential profiles that use a RADIUS user** ([#303](https://github.com/alexandervazquez98/ZeroRadius/issues/303)). A profile can take its password from a RADIUS user instead of storing a copy: automation, rotation and config backup read the current one on each use. Only users in the group `zr-service-accounts` with a `Cleartext-Password` can be used; **Users → Edit → Allow as service account** adds them, and only a superadmin can save the profile. Adds the column `credential_profiles.source` (migration `w0123e8`).
- **Device access: search** ([#304](https://github.com/alexandervazquez98/ZeroRadius/issues/304)). One search box in **NAS management** matches any column on every page and combines with the category filter (`q` in `GET /device-access/nas`); another one in **Credential profiles** matches the name, the description and the set/unset columns, never a username or a secret.
- **Device access: model suggestions and Automation support** ([#305](https://github.com/alexandervazquez98/ZeroRadius/issues/305)). The **Model** field suggests the automation platforms first, then common Oxidized models; any other value can still be typed. A model that Automation and Credential rotation do not support shows a warning in the form, the bulk assignment and the CSV import (per row, not an error), and the NAS table has an **Automation** column. `GET /device-access/nas` returns `automation_supported` and `automation_platforms`; the bulk endpoints return `warnings`.

### Changed

- **NAS models are saved in lowercase** ([#305](https://github.com/alexandervazquez98/ZeroRadius/issues/305)), and the automation engine ignores case, so `Moxa` and `moxa` behave the same. Existing rows are not changed.

### Fixed

- **Automation only offered the first 200 NAS** ([#304](https://github.com/alexandervazquez98/ZeroRadius/issues/304)). The device list of the **Automation** page now reads every page.

---

## [v1.15.1] - 2026-12-22

RADIUS shared secret rotation now works on Moxa switches, and closing a manual
review records which secret the device ended with.

> **Upgrade note:** no migration and no new setting. The fix is in the
> `backend`, `frontend` and `ansible` images. Primary: `scripts/deploy/deploy.sh
> v1.15.1` from the checkout, following
> [docs/upgrade-runbook.md](docs/upgrade-runbook.md). The script only rebuilds
> the automation runner when `COMPOSE_PROFILES` in `.env` includes `netdevops`;
> otherwise rebuild it afterwards, with the compose files of this server:
> `docker compose --profile netdevops up -d --build --no-deps ansible`. Until
> the runner is updated, do not rotate RADIUS secrets on Moxa devices. API
> clients of `POST /credential-rotation/radius-secrets/{nas_id}/resolve` must
> send `{"outcome": "new" | "previous"}`. To roll back: retag the
> `rollback-v1.15.0` images and check out v1.15.0; rebuild `ansible` from that
> checkout.

### Changed

- **Mark resolved records the outcome of a RADIUS secret manual review** ([#306](https://github.com/alexandervazquez98/ZeroRadius/issues/306)). The panel asks whether the device ended with the new or the previous secret; the row becomes `done` (with **Last rotated**) or `reverted`, and the audit entry keeps the choice. `POST /credential-rotation/radius-secrets/{nas_id}/resolve` now requires `{"outcome": "new" | "previous"}` (`422` otherwise).

### Fixed

- **RADIUS secret rotation always failed on Moxa switches** ([#306](https://github.com/alexandervazquez98/ZeroRadius/issues/306)). Each Moxa task opened its own SSH session, and the switch rejected every login after its key changed, so the NAS ended in manual review (and a switch with two ZeroRadius servers could be left half changed). The change of every entry, the save and the confirmation now run in one session. When the device accepted the new secret on every entry but the change could not be confirmed (or, on Moxa, saved), the rotation continues with the new secret and shows a warning instead of going to manual review.

---

## [v1.15.0] - 2026-12-21

NetDevOps phase 3 (#263): an Ansible automation engine, device local account
rotation with audited reveal, and RADIUS shared secret rotation, plus 16-character
generated passwords and a test dependency security update.

> **Upgrade note:** 3 migrations (`t0123e5` → `v0123e7`), all additive (new
> tables `automation_runs`, `nas_local_accounts`, `credential_rotation_jobs`,
> `nas_secret_rotations`), so replicas still on v1.14.0 keep working until
> they update. No setting is required: the new features belong to the
> Credential rotation module, which stays off after the upgrade. Every image
> is rebuilt because the version changes. Primary: `scripts/deploy/deploy.sh
> v1.15.0` from the checkout, following
> [docs/upgrade-runbook.md](docs/upgrade-runbook.md). Replicas with the update
> agent: authorize the update on the **Nodes** page once the primary has
> soaked. To use the automation engine later: `ANSIBLE_API_TOKEN` and the
> `netdevops` compose profile on the primary
> ([automation-engine.md](docs/netdevops/automation-engine.md)); RADIUS secret
> rotation also needs `RADIUS_SERVER_ADDRESSES` and stays off without it
> ([credential-rotation.md](docs/netdevops/credential-rotation.md)). To roll
> back: run `alembic downgrade s0123e4` in the backend, then retag the
> `rollback-v1.14.0` images and check out v1.14.0.

### Added

- **Automation engine** (#274): with the `credential_rotation` module enabled,
  the primary runs Ansible playbooks through `ansible-runner` in a new runner
  container (`ansible` compose service, profile `netdevops`, image built from
  `ansible/`) with pinned vendor collections (`cisco.ios`, `cisco.nxos`,
  `arubanetworks.aoscx`, `community.routeros`) and a new `zr.moxa` collection
  for Moxa switches (verified on EDS-G516E V6.7). The inventory comes from the
  Device access data and credentials from the vault, sent only in an internal
  request and kept only in RAM during the run; they are never stored, logged
  or shown, and are masked in the output. Each run is recorded (who, purpose,
  targets, state, per-host result, masked output) on the new **Automation**
  page, with the read-only `zr_show_version` playbook to test access. Runs
  requested on a replica are refused. Needs `ANSIBLE_API_TOKEN` in `.env`.
  Migration `t0123e5` adds `automation_runs`. Guide:
  [docs/netdevops/automation-engine.md](docs/netdevops/automation-engine.md).
- **Device local account rotation** (#270): with `credential_rotation` on,
  ZeroRadius manages one local emergency account per device (unique
  username and 16-character password, kept in the vault) and rotates it
  through the automation engine: the new account is created and confirmed
  in the running configuration before the old one is deleted, so a device
  always keeps a working account. RADIUS users are never changed. The new
  **Credential rotation** page runs a dry run on all devices, a category or
  selected devices and rotates those that passed after confirmation.
  Admins, superadmins and helpdesk can reveal a device's account; every
  view is audited and the first one triggers a rotation 8 hours later.
  Migration `u0123e6` adds `nas_local_accounts` and
  `credential_rotation_jobs`. Guide:
  [docs/netdevops/credential-rotation.md](docs/netdevops/credential-rotation.md).
- **RADIUS shared secret rotation** (#271): the **RADIUS secrets** tab of the
  Credential rotation page changes the shared secret of single-IP NAS on the
  device (only the entries pointing to the new `RADIUS_SERVER_ADDRESSES`;
  configuration saved) and in ZeroRadius, waits for the FreeRADIUS client
  cache and verifies with a real RADIUS login of the service account. A
  failed verification restores the previous secret; a NAS that still cannot
  authenticate is held for manual review, where a superadmin can show the
  candidate secrets and close the review. Authentications of a device may
  fail for up to a minute while its secret rotates. Migration `v0123e7`
  adds `nas_secret_rotations` and the job `target`.

### Fixed

- **Generated passwords** (#295): **Generate password** on Users now creates
  16-character passwords instead of 20. Moxa switches accept at most 16
  characters over RADIUS, so the longer generated passwords were always
  rejected by them.

### Security

- **Frontend test dependencies**: `jsdom` 24 → 30, which brings `parse5`
  8.1.1 (GHSA-wp8c-jm64-5g84, denial of service). Test-only dependency; the
  built frontend is unchanged. The test setup gives jsdom's `Blob` the
  `stream()` method that MSW needs for file downloads.

---

## [v1.14.0] - 2026-12-21

First NetDevOps release (#263): optional modules, an encrypted credential
vault for NAS logins, and configuration backup and versioning with Oxidized.

> **Upgrade note:** 4 migrations (`p0123e1` → `s0123e4`), all additive (new
> tables `modules`, `credential_profiles`, `nas_management`,
> `nas_backup_status` and one new column), so replicas still on v1.13.2 keep
> working until they update. No setting is required: every module is off after
> the upgrade. Every image is rebuilt because the version changes. Primary:
> `scripts/deploy/deploy.sh v1.14.0` from the checkout, following
> [docs/upgrade-runbook.md](docs/upgrade-runbook.md). Replicas with the update
> agent: authorize the update on the **Nodes** page once the primary has
> soaked. To use the modules later: `ZR_VAULT_KEY` for Device access
> ([credential-vault.md](docs/netdevops/credential-vault.md)), copied to every
> replica that may be promoted, plus `OXIDIZED_API_TOKEN` and the `netdevops`
> compose profile on the primary for Config backup
> ([config-backup.md](docs/netdevops/config-backup.md)). To roll back: run
> `alembic downgrade o0123e0` in the backend, then retag the
> `rollback-v1.13.2` images and check out v1.13.2.

### Added

- **Config history, diffs and notifications** (#269): per-NAS page with the
  stored configurations, the syslog messages that tell who changed what, a
  side-by-side diff of any two versions and an audited download. Auditors can
  open it. Notifications when a configuration changes, when a backup fails
  (once until it succeeds again) and when a backup is older than 24 h. Restore
  runbook per vendor in `docs/netdevops/config-restore.md`.
- **Moxa model for config backup** (#268): ZeroRadius ships an Oxidized model
  for Moxa managed switches (model `moxa`), verified on EDS-G516E firmware
  V6.7. Passwords, shared keys and SNMP communities are removed, and an
  unchanged switch makes no commit.
- **Config backup on change** (#267): a configuration-change syslog message
  (Cisco `%SYS-5-CONFIG_I`, NX-OS `%VSHD-5-VSHD_SYSLOG_CONFIG_I`, MikroTik
  `... added/changed/removed by <user>`) from a NAS with Backup on asks
  Oxidized to back it up next. A burst of changes makes one request after
  `OXIDIZED_CHANGE_DELAY_SECONDS` (default 60). Syslog ingest is unaffected
  when Oxidized is down or the module is off.
- **Config backup with Oxidized** (#266): with the `config_backup` module
  enabled, Oxidized backs up the configuration of every NAS with Backup on
  into a Git repository, one commit per change. Its node list comes from the
  Device access data, so no Oxidized file lists devices. The backend starts
  and stops the Oxidized container with the module (compose profile
  `netdevops`, primary only) and needs `OXIDIZED_API_TOKEN` in `.env`. New
  **Config Backup** page with the last successful backup per NAS and a
  **Stale** flag after 24 hours. Optional push to a remote. Migration
  `r0123e3` adds `nas_backup_status`. Guide:
  [docs/netdevops/config-backup.md](docs/netdevops/config-backup.md).
- **Device access module** (#265): management data for each NAS (vendor,
  Oxidized model, management IP, SSH/Telnet, port, backup flag) and
  credential profiles (username, password, enable secret) encrypted at rest
  with the `ZR_VAULT_KEY` key from the environment. Credentials are
  write-only in the API and every create, change or service read is audited.
  Bulk assignment by NAS category and by CSV. The FreeRADIUS `nas` table is
  not changed. Config backup and credential rotation now require Device
  access. Migration `q0123e2` adds `credential_profiles` and
  `nas_management`. Guide: [docs/netdevops/credential-vault.md](docs/netdevops/credential-vault.md).
- **Optional modules** (#264): a superadmin enables or disables the NetDevOps
  modules (config backup, credential rotation, change control, compliance)
  on the new **Modules** page. Every module is off after the upgrade; a
  disabled module's endpoints answer `404`, its pages and menu entries are
  hidden, and its background jobs run only while it is enabled and only on
  the primary. Each change is in the admin audit log with the old and new
  state. Migration `p0123e1` adds the `modules` table. Guide:
  [docs/netdevops/](docs/netdevops/README.md).

---

## [v1.13.2] - 2026-12-21

Patch release: replica update orders no longer roll back on a healthy replica.

> **Upgrade note:** no migration and no setting. Primary:
> `scripts/deploy/deploy.sh v1.13.2` from the checkout, following
> [docs/upgrade-runbook.md](docs/upgrade-runbook.md). Replicas: update **by
> hand** this once (check out `v1.13.2`, `./scripts/start.sh up -d --build
> --wait`), because their installed agent still has the bug; later releases
> can use update orders from the **Nodes** page. To roll back: retag the
> `rollback-v1.13.1` images and check out `v1.13.1`.

### Fixed

- **Replica update agent always rolled back** (#290): the health gate read
  `SHOW REPLICA STATUS` without column names, so replication was always
  reported as `IO unknown, SQL unknown` and every update order ended
  `rolled_back`. Replicas on v1.13.0 or v1.13.1 run the faulty agent: apply
  the release that carries this fix to them by hand once (`start.sh` build +
  `up -d --wait`); later releases can use update orders again.

---

## [v1.13.1] - 2026-12-20

Documentation release: the production upgrade runbook.

> **Upgrade note:** no migration and no setting. Every image is rebuilt
> because the version changes (`radius` reports it in the heartbeat). Primary:
> `scripts/deploy/deploy.sh v1.13.1` from the checkout, following
> [docs/upgrade-runbook.md](docs/upgrade-runbook.md). Replicas with the update
> agent: authorize the update on the **Nodes** page once the primary has
> soaked. To roll back: retag the `rollback-v1.13.0` images and check out
> v1.13.0.

### Documentation

- Upgrade runbook (`docs/upgrade-runbook.md`): the order to apply a release in
  production and the checks before and after each node, including how to pick
  `DEPLOY_COMPOSE` from the compose files the stack was started with (an
  untracked `docker-compose.override.yml` is loaded only by a plain
  `docker compose`), running `deploy.sh` detached from the SSH session, and
  the checks before authorizing a replica update. `docs/deployment.md`
  explains when installing the update agent needs the radius container
  recreated, and lists `UPDATE_RUNNING_TIMEOUT_MINUTES`.

---

## [v1.13.0] - 2026-12-20

Staged deploys: the primary updates itself with a health gate and automatic
rollback, nodes report their version, and a superadmin authorizes each
replica update, which an agent on the replica applies and rolls back on its
own.

> **Upgrade note:** four database migrations, Alembic `k0123dc -> l0123dd ->
> m0123de -> n0123df -> o0123e0` (new column `node_heartbeats.app_version`,
> tables `update_orders`, `deployments`, `primary_health`, and the report
> columns), all additive, applied by the backend on start. Every service is
> rebuilt, `radius` included (version file and heartbeat site).
>
> - **Primary:** this release brings `scripts/deploy/deploy.sh`. Run it from
>   a copy of the tag, not from the checkout it updates (the backend
>   bind-mounts the checkout, so a rollback must restore it):
>   `git -C ~/zeroradius fetch --tags origin && mkdir -p /tmp/zr-deploy &&
>   git -C ~/zeroradius archive v1.13.0 scripts/deploy | tar -x -C /tmp/zr-deploy &&
>   DEPLOY_ROOT=~/zeroradius bash /tmp/zr-deploy/scripts/deploy/deploy.sh v1.13.0`
>   (set `DEPLOY_COMPOSE` if the stack is not started with `scripts/start.sh`).
>   It dumps the database, tags `rollback-v1.12.0`, and rolls back by itself
>   (Alembic downgrade to `k0123dc` included) if the health check fails.
> - **Replicas:** update by hand this time (`git checkout v1.13.0`,
>   `bash scripts/start.sh build`, `bash scripts/start.sh up -d`): older
>   radius images do not send the update report. Then install the update
>   agent (`sudo scripts/deploy/install-update-agent.sh`, then
>   `bash scripts/start.sh up -d` so radius mounts `.update-agent`). From the
>   next release on, replicas are updated by order from the Nodes page.

### Added

- Schema compatibility rule and staged update docs (#253): migrations stay
  backward compatible for one version, and a release that cannot be is flagged
  in its CHANGELOG section with `**Replica-incompatible:** <reason>`.
  `scripts/deploy/deploy.sh` reads the marker for the deployed tag, prints it in
  the plan and at the end, and records it in the new nullable
  `deployments.replica_incompatible` (migration `o0123e0`); replica update
  orders for that release are refused with the reason and a pointer to the
  manual update. `docs/ha-guide.md` documents the staged update, the manual
  replica update and rollback including the database restore;
  `docs/releasing.md` documents the rule and the marker.
- Replica update agent (#252): `scripts/deploy/update-agent.sh`, run on each
  replica by a systemd timer (`scripts/deploy/install-update-agent.sh`), applies
  the node's update order. It accepts an order only when its tag exists in
  origin and resolves to the recorded commit SHA, claims it and waits for the
  primary to mark it `running` (a cancel and a claim cannot both win), then
  tags rollback images, checks out, builds and starts the replica services.
  Health gate: containers, replication IO/SQL and lag (`UPDATE_AGENT_MAX_LAG`),
  Status-Server and a heartbeat on the new version; any failure, signal or
  interrupted run rolls back. The agent reports progress through the heartbeat
  (new `node_heartbeats.update_order_id` / `update_state`, migration
  `n0123df`); the primary applies it to the order, marks a `running` order
  with no result after `UPDATE_RUNNING_TIMEOUT_MINUTES` (default 120) as
  failed, and the Nodes page shows the last report. Shared shell helpers moved
  to `scripts/deploy/lib.sh`.
- Replica update orders (#251): a superadmin authorizes updating one replica to
  the primary's release from the Nodes page (password re-entry, audited as
  `update_order_authorize` / `update_order_cancel`). The API enforces the
  rules: the primary must stay green on its version for `UPDATE_SOAK_MINUTES`
  (default 60), one update at a time, an order expires after
  `UPDATE_ORDER_TTL_MINUTES` (default 30), and a failed update of another node
  blocks new orders. `GET /nodes` adds `update` per replica and
  `primary_health`; new `POST /nodes/{node_name}/update-orders` and
  `POST /nodes/update-orders/{order_id}/cancel`. `scripts/deploy/deploy.sh`
  now records each successful deploy (tag, commit SHA) in the new
  `deployments` table, so deploy the primary with it before updating replicas.
  Upgrade: Alembic `l0123dd -> m0123de` adds the tables `update_orders`,
  `deployments` and `primary_health` (additive). The replica-side agent that
  applies an order is #252.
- Nodes page shows the version each node runs and marks a node degraded when
  its version differs from the primary's. The radius image reports its version
  (`radius/VERSION`, bumped by the release script) in the node heartbeat
  (#249). Upgrade: Alembic `k0123dc -> l0123dd` adds the nullable column
  `node_heartbeats.app_version`; rebuild `radius` on every node, primary first.
- `scripts/deploy/deploy.sh` applies a release tag on the primary: database
  dump when the release has a migration, rollback image tags, build, health
  gate (containers, `/health`, app version, Alembic head, Status-Server, a
  heartbeat on the new version) and automatic rollback, with an Alembic
  downgrade first when a migration ran. Operator-run from the CLI; see
  `docs/deployment.md` 6.5 (#250). `GET /health` now also returns the running
  `version`.

---

## [v1.12.0] - 2026-12-19

Backup visibility: run details and notifications with a header bell, full
backup progress and ETA, and a latest backup card and node details on the
Nodes page.

> **Upgrade note:** one database migration, Alembic `j0123db -> k0123dc`
> (new table `notifications`), applied by the backend on start. Take a
> database backup and tag the current images as `rollback-v1.11.1` before
> rebuilding. Rebuild `backend` and `frontend`, then restart `backup`
> (`docker restart radius-backup`) so it runs the new `zr-backup.sh`. To roll
> back, restore the database backup and retag the rollback images.

### Added

- Backup notifications (#197): `full.json` and `GET /system/backup-status`
  now record each full backup's start, end, duration and size. The primary's
  backend creates a notification for every finished full backup (`info` or
  `error`) and one `warning` when the backup status turns to alert; a
  restart or a second worker never repeats one. A bell in the header shows
  the unread count and acknowledges for every admin (who and when are
  recorded). New table `notifications` (Alembic `k0123dc`) and admin API
  `/notifications` (see `docs/api-reference.md`).
- Full backup progress (#194): while a full backup runs, the backup service
  writes `full.progress.json` (bytes done and total, percentage, ETA) and logs
  a line every 10 %. `GET /system/backup-status` returns it as `running`
  (`null` when idle), and the header **Backup** indicator turns blue with
  `Full backup running: 40 %, about 4 min left` in its tooltip.
- Nodes page backup card and node details (#199): a **Latest backup** card
  shows the last full backup (result, start, end, duration, size, file), the
  last binlog copy and the next scheduled full backup in UTC and local time,
  red with the reasons on alert. Clicking a node opens its details with every
  heartbeat field and threshold, and on the primary its latest backup.
  `GET /system/backup-status` adds `next_full_at` (from `BACKUP_TIME`).

---

## [v1.11.1] - 2026-12-17

### CI

- Release automation (#216): **Actions → Release PR** (input `minor` or
  `patch` and a release name) moves *Unreleased* into the new version, bumps
  `frontend/package.json`, `backend/app/main.py` and the README badge, and
  opens the release PR; merging it creates the `vX.Y.Z` tag and the GitHub
  Release with that CHANGELOG section as notes. Logic in
  `scripts/release/release.py`; guide in `docs/releasing.md`.

---

## [v1.11.0] - 2026-12-17

Supply chain hardening: every known dependency vulnerability fixed, pnpm
with blocked install scripts, and CI on every pull request.

> **Upgrade note:** no database migration. Rebuild `backend` and `frontend`.
> The backend moves to FastAPI 0.168 / Starlette 1.10 and aiomysql 0.3.2; the
> frontend image now builds on Node.js 22 with pnpm, which corepack downloads
> from the npm registry during the build. Tag the current images as
> `rollback-v1.10.4` before rebuilding.

### Security

- All known vulnerabilities in dependencies are fixed, and CI now fails on
  any new one (`pnpm audit` and `pip-audit`, every severity).
  - Backend runtime: FastAPI 0.109.0 → 0.168.1 (Starlette 0.35.1 → 1.10.0,
    16 advisories) and aiomysql 0.2.0 → 0.3.2 (local file read from a
    malicious server).
  - Frontend runtime: axios 1.14 → 1.22 (37 advisories) and React Router
    6 → 7.18 (open redirects, ReDoS; the 6.x line gets no fix).
  - Tests: `python-jose` removed (critical, no fix; the auth tests now use
    PyJWT like the backend), anyio 4.14.2, and the RADIUS test requirements
    pin pytest-asyncio 1.5.0 so they install with pytest 9 again.
  - ESLint 8 and its plugins removed: there was no ESLint config, so `lint`
    never worked, and they carried most of the remaining advisories.
- `frontend/` and `e2e/` move from npm to **pnpm** (pinned through
  `packageManager`; npm refuses to install). Dependency lifecycle scripts are
  blocked, versions younger than a day are not installed, and git/tarball
  transitive dependencies and provenance downgrades are rejected
  (`pnpm-workspace.yaml`). The frontend image builds with
  `pnpm install --frozen-lockfile` through corepack.
- CI: GitHub Actions pinned to commit SHAs, a dependency audit job, and a job
  that starts the backend on MariaDB 10.11 and logs in through aiomysql.

### Dependencies

- Backend test tooling: pytest 9.0.3 together with the plugins that pin it,
  pytest-asyncio 1.5.0 and pytest-playwright 0.10.0.
- Frontend toolchain: Vite 8, Vitest 5 (with `@vitest/coverage-v8` 5) and
  `@vitejs/plugin-react` 6, upgraded together because each requires the
  others. Vitest 5 needs Node.js 22, so CI and the frontend image build stage
  move from Node.js 20 (end of life) to Node.js 22. The served image is
  unchanged (nginx).

### CI

- GitHub Actions workflow runs the backend fast tests, the frontend tests and
  the frontend build on every pull request and push to `main`, and fails a
  pull request that does not update `CHANGELOG.md` (opt out with the
  `skip-changelog` label; Dependabot pull requests are exempt).
  `python-jose`, imported by the auth tests, is now in
  `backend/requirements-test.txt`. Three backend tests that failed on every
  run were brought up to date: the access policy unique-key tests now expect
  the single `uq_unpm_target_key` left by migration `b92d5e1`, and the
  OpenAPI prefix test reads the schema from the app instead of
  `/openapi.json`, which `DISABLE_DOCS` hides.

### Documentation

- HA setup gaps found while adding the first replica: publishing MariaDB on a
  primary started with plain `docker compose` (`docker-compose.override.yml`,
  now git-ignored, with `DB_LOCAL_HOST` unset), filtering 3306 in Docker's
  `DOCKER-USER` chain because ufw does not filter published ports, the
  `radius-server` restart loop on a node's first start, and Docker address
  pools that overlap site routes.

---

## [v1.10.4] - 2026-12-11

Syslog: the 7-day range needs a selective device filter.

> **Upgrade note:** no database migration. Rebuild `backend` and `frontend`.

### Fixed

- **Syslog: the 7-day range no longer applies to partial IP prefixes** (#205).
  A 7-day query with a prefix such as `10.` could not use the date part of the
  `(device_ip, received_at)` index and scanned every retained month (minutes on
  a large table). The wider range now needs a full device IP, or a NAS name
  that matches at most 50 NAS; otherwise the 8-hour limit applies.
- **Syslog: a full device IP matches that device exactly** (#205). Before,
  `10.3.1.1` also matched `10.3.1.10`-`10.3.1.199`. Partial prefixes such as
  `192.168` still match every address that starts with them.

---

## [v1.10.3] - 2026-12-11

Syslog dashboard: filter by NAS name, and search up to 7 days when filtering by device.

> **Upgrade note:** no database migration. Rebuild `backend` and `frontend`.
> Optional new setting `SYSLOG_QUERY_FILTERED_MAX_HOURS` (default 168) caps the
> range of a query filtered by device IP or NAS name. `SYSLOG_QUERY_MAX_HOURS`
> (default 8) still applies without those filters and sets the default window.

### Added

- **Syslog: filter by NAS name** (#205). `GET /syslog`, `GET /syslog/export`
  and the dashboard take a `nas_name` filter (case-insensitive substring of a
  registered NAS shortname). Events from unregistered IPs do not match it.

### Changed

- **Syslog: up to 7 days when filtering by device** (#205). With a
  `device_ip` or `nas_name` filter, the time range may be up to
  `SYSLOG_QUERY_FILTERED_MAX_HOURS` (default 168 h); without them it stays at
  8 h. `GET /syslog` now reports `default_range_hours` and
  `filtered_max_range_hours`, and `max_range_hours` is the limit for the
  request's filters.

---

## [v1.10.2] - 2026-12-11

Syslog dashboard: CSV export of the filtered events and a page count in the pager.

> **Upgrade note:** no database migration. Rebuild `backend` and `frontend`.
> Optional new setting `SYSLOG_EXPORT_MAX_ROWS` (default 50000) caps the rows in
> one export.

### Added

- **Syslog CSV export.** The Syslog dashboard has an **Export CSV** button that downloads every event matching the current filters (`GET /syslog/export`), up to `SYSLOG_EXPORT_MAX_ROWS` (default 50000) rows, with a warning when the file was truncated (#201).
- **Syslog page count.** `GET /syslog` returns `total`, the matching events in the window, and the pager shows "Page N of M · T events" (#201).

---

## [v1.10.1] - 2026-12-11

Documentation for upgrading to v1.10.0, from the first real upgrade.

> **Upgrade note:** no application changes (docs, `.env.example` and the
> executable bit of `scripts/start.sh`). A server on v1.10.0 needs nothing; the
> sidebar keeps showing `v1.10.0` until the frontend is rebuilt. Servers on
> v1.9.0 or older: follow `docs/deployment.md` §6.5 "Upgrading an existing
> server to v1.10.0" with this tag.

### Changed

- **`.env.example` lists every setting a server needs.** It adds
  `SYSLOG_API_KEY`, `RADIUS_STATUS_SECRET`, `NTP_SERVER` and `RADIUS_DEBUG`,
  shows the optional RADIUS, MariaDB, syslog and replica settings commented
  with their defaults, and drops the duplicated `SESSION_MAX_HOURS` and the
  unused `RADIUS_SECRET` (also removed from `docs/deployment.md` §2).
- **Upgrade guide for v1.10.0** (`docs/deployment.md` §6.5): backup and
  rollback images, completing `.env`, backend first, checks, and a tested
  rollback (`alembic downgrade g0123d8`). The general procedure now says to
  keep the server's compose files and no longer runs `alembic upgrade head`
  by hand, which can collide with the backend's own run at start.

### Fixed

- **Upgrade guide fixes from the first v1.10.0 upgrade** (`docs/deployment.md`
  §6.5): the backup step sets `umask 077` so the dump and `.env` copy are
  private; step 2 explains that the `v1.10.0` tag still has the old
  `.env.example`; step 4 starts `syslog` with the backend when
  `SYSLOG_API_KEY` is new, so no syslog is lost; `BACKUP_TIME` is UTC; and the
  first full backup can take minutes.
- **`scripts/start.sh` is executable again**, so `./scripts/start.sh` works
  in a fresh clone as the docs say.
- **`docs/deployment.md` no longer shows `seed_admin --check`**, an option the
  script does not have, and counts six containers (with `backup`).

---

## [v1.10.0] - 2026-12-10

High availability (HA epic #162, phases 2-4): per-site read-only replicas,
scripts to join, promote and repoint them, scheduled backups with
point-in-time recovery, node heartbeat and Nodes page, and optional
Prometheus/Grafana/Alertmanager monitoring.

> **Upgrade note:** a single server keeps working as before: `NODE_ROLE`
> defaults to `primary`, and replicas and monitoring are opt-in.
> Rebuild and restart everything (`docker compose up -d --build`).
> - The backend applies migrations `h0123d9` (tables `node_heartbeats` and
>   `ha_beacon`) and `j0123db` (merge, no changes) at start.
> - `radius-db` restarts with binary logging on, which briefly cuts
>   FreeRADIUS off from the database; plan for a week of binary logs on disk.
> - The new `backup` service starts by default and writes to `BACKUP_DIR`
>   (`./backups` if unset); point it at storage on another machine.
> - The new `syslog_spool` volume is created automatically.

### Added

- **Replica nodes for high availability** (HA epic, #154). The new
  `NODE_ROLE` setting (`primary`, the default, or `replica`) selects what a
  node runs. A replica runs only MariaDB, as a read-only GTID replica, and
  FreeRADIUS, which authenticates from it and sends accounting and the
  authentication log to `DB_PRIMARY_HOST` through the store-and-forward
  queue, so a site keeps authenticating while the primary is unreachable.
  `scripts/start.sh` leaves out the panel, backend and syslog on a replica.
  New optional settings: `DB_LOCAL_HOST`, `DB_PRIMARY_PORT`,
  `DB_BIND_ADDRESS` and `DB_BINLOG_EXPIRE_DAYS`.
  `scripts/ha/replication-status.sh` shows replication and its lag. See
  `docs/deployment.md` §6.7.
- **Scripts to join, promote and repoint replicas** (HA epic, #155).
  `scripts/ha/join-replica.sh` copies the database from the primary and
  starts GTID replication in one run; `promote.sh` turns a replica into the
  primary (and refuses while the old primary still accepts writes);
  `repoint.sh` makes the other replicas follow the new primary. The new
  `docs/ha-runbook.md` gives the failover order, including moving the stable
  primary name. New settings: `DB_REPLICATION_PASSWORD` (required for these
  scripts) and `DB_REPLICATION_USER` (default `zr_repl`).
- **Syslog from replica sites** (HA epic, #156). A replica now runs the
  syslog forwarder, which posts its site's syslog to the primary
  (`SYSLOG_FORWARD_URL`, `SYSLOG_FORWARD_TLS_VERIFY`); only the primary stores
  and hashes syslog, so the hash chain keeps one writer. Ingest commits one
  batch at a time, so the chain stays valid when several sites forward at
  once, and the hashing job starts only on `NODE_ROLE=primary`.
- **Scheduled backups and point-in-time recovery** (HA epic, #157). A new
  `backup` service on the primary takes a nightly `mariadb-backup` full
  backup and copies the binary logs every few minutes to `BACKUP_DIR`, a
  directory the operator mounts from another machine, and keeps
  `BACKUP_RETENTION_DAYS` of them. `scripts/backup/restore.sh --to
  "YYYY-MM-DD HH:MM"` restores the database to that minute (UTC). A
  **Backup** indicator in the panel header turns red when a backup fails or
  is too old (`GET /system/backup-status`). New optional settings:
  `BACKUP_DIR`, `BACKUP_TIME`, `BACKUP_RETENTION_DAYS`,
  `BACKUP_BINLOG_INTERVAL`, `BACKUP_MAX_AGE_HOURS` and
  `BACKUP_BINLOG_MAX_AGE_MINUTES`. See `docs/backup-runbook.md`.
- **Node heartbeat and Nodes page** (HA epic, #158). Every RADIUS node sends
  a heartbeat every `HEARTBEAT_INTERVAL` seconds (default 60) through its
  write queue to the primary, with its role, replication lag, queue backlog
  and Status-Server result. The new **Nodes** page (admin, `GET /nodes`)
  shows each node green, yellow or red; a node without a heartbeat for
  `NODE_STALE_SECONDS` (default 180) is shown as unreachable. Nodes appear
  after their first heartbeat. New optional settings: `HEARTBEAT_INTERVAL`,
  `HEARTBEAT_PORT`, `NODE_STALE_SECONDS`, `NODE_LAG_WARN_SECONDS`,
  `NODE_BACKLOG_WARN`. New tables `node_heartbeats` and `ha_beacon`
  (migration `h0123d9`).
- **Monitoring with Prometheus, Grafana and Alertmanager** (HA epic, #159).
  A new `monitoring/` stack runs on a separate host: Prometheus scrapes every
  node, Alertmanager emails alerts through SMTP (node down, replication lag,
  queue growing, backup failure, database down) and Grafana ships overview,
  RADIUS and database dashboards. Nodes run MariaDB and FreeRADIUS
  (Status-Server) exporters with the optional `metrics` profile, and the
  primary serves `GET /metrics` with `METRICS_TOKEN`. New settings:
  `METRICS_BIND_ADDRESS`, `METRICS_DB_USER`, `METRICS_DB_PASSWORD`,
  `METRICS_TOKEN`; `scripts/monitoring/create-exporter-user.sh` creates the
  read-only monitoring account. See `docs/monitoring.md`.
- **HA guide** (`docs/ha-guide.md`): builds a multi-site system end to end
  (primary, backups, replica sites, NAS, checks) and says what to do for
  each kind of failure, linking the HA and backup runbooks.
- **HA failure tests** (HA epic, #160). `docs/ha-failure-tests.md` sets the
  recovery targets and records the procedure, expected and observed result
  of five failure scenarios: FreeRADIUS node down, replica down and resync,
  a one-hour link cut with queue drain, primary down plus promotion, and the
  old primary back as a replica. All pass with no acknowledged record lost;
  the gaps found are tracked in #179 and #180. `tests/ha-lab/lab.sh` builds
  the three-node lab with NAS simulators and reports failover time and data
  loss exactly.

### Changed

- **MariaDB keeps a binary log** on every node (GTID, row format, 7 days by
  default), with a `server_id` derived from `NODE_NAME`. **Upgrade:** the
  next `docker compose up -d` restarts `radius-db` with these options, which
  briefly cuts FreeRADIUS off from the database; plan for the extra disk
  space of a week of binary logs.
- **The syslog forwarder queues on disk** (#156): events waiting for the
  backend (or the primary) are kept in a SQLite file on the new
  `syslog_spool` volume, so they survive restarts, and a batch is removed
  only after the backend accepted it (a batch can be sent twice after a
  crash). `SYSLOG_MAX_BUFFER` keeps bounding it.

### Fixed

- **The sidebar shows the real version.** It always said `v1.0.0`; it now
  reads the version from `frontend/package.json` at build time, so it
  follows every release.
- **Migrations run again after merging v1.9.0 into the HA work.** The HA
  migration `h0123d9` and the v1.8.2 migration `i0123da` both followed
  `g0123d8`, which left two Alembic heads and stopped the backend from
  migrating at start. The empty merge migration `j0123db` joins them; it
  changes no schema or data.
- **A demoted primary no longer comes back writable** (#179). After a
  promotion the old primary's containers still say `NODE_ROLE=primary` and
  restart on their own when its host returns. With the new optional
  `HA_PRIMARY_NAME` (the stable DNS name of the primary, same on every node),
  `radius-db` asks that name on every start of a primary which server
  answers; if another server answers and accepts writes, the node starts
  read-only and logs why. Its FreeRADIUS keeps accounting in the queue, which
  reaches the new primary after the rejoin. If the name does not answer, the
  node starts writable as before. The Nodes page shows two primaries that
  report at the same time in red, and the new `MultiplePrimaries` alert
  fires for each of them.
- **Promoting a replica no longer interrupts authentication at its site**
  (#180). The promotion recreated the database and FreeRADIUS of the
  promoted node while its NAS's other server was the failed primary: 43 s
  without RADIUS on the lab. After `promote.sh` the runbook now runs
  `./scripts/start.sh up -d --no-recreate`, which adds the panel, backend and
  backups and leaves FreeRADIUS, syslog and the database running.
  `promote.sh` leaves a marker in the database volume so that database stays
  writable if it restarts before its containers are recreated with the
  primary role (`./scripts/start.sh up -d`, later); `join-replica.sh`
  removes it and makes the node read-only.
- **HA docs reachable and runbook commands corrected.** The README and
  `docs/architecture.md` now link the HA guide, HA and backup runbooks,
  monitoring and failure tests. The runbooks and the hints printed by
  `join-replica.sh` and `repoint.sh` said `./scripts/start.sh`, which without
  arguments only prints the Compose help: they now say
  `./scripts/start.sh up -d`. A replica runs `syslog` too.

---

## [v1.9.0] - 2026-12-09

Syslog dashboard: NAS names and an event detail view.

> **Upgrade note:** rebuild backend and frontend
> (`docker compose up -d --build backend frontend`). No database migration.

### Added

- **syslog:** the Syslog dashboard table shows the registered NAS name next to
  the device IP, and `GET /syslog` returns it as `nas_name` (#187).
- **syslog:** a View details button (eye icon) on each event opens a detail modal with the full
  message, local and UTC time, NAS, severity, facility, program and hash chain
  values (#187).

---

## [v1.8.2] - 2026-12-09

Fixes two policy screens in the UI.

> **Upgrade note:** rebuild backend and frontend
> (`docker compose up -d --build backend frontend`). The backend runs migration
> `i0123da` at start; it only deletes the `Description := 'Created via UI'`
> placeholder from policies that have other attributes.

### Fixed

- Access Policies → Assignments: the selected user can be cleared (click it
  again, Esc or the × control), the header **Add Policy** lets you pick any
  user, and deleting a user's last policy returns the panel to its empty
  state (#150).
- RADIUS Policies: creating a policy no longer adds a
  `Description := 'Created via UI'` reply attribute. A new policy stays in the
  UI, marked unsaved, until its first attribute is saved (#151).
- Migration `i0123da` removes existing `Description := 'Created via UI'` rows
  from policies that have other attributes. A policy whose only row is that
  placeholder keeps it, so it stays listed (#151).

---

## [v1.8.1] - 2026-12-03

Fixes accounting stopping after a NAS reboot (store-and-forward queue from
v1.8.0).

> **Upgrade note:** recreate `radius-server` (`docker compose up -d --build`).
> Accounting records already stuck in the queue are written once it runs.

### Fixed

- **Accounting no longer stops after a NAS reboot** (#170). An
  Accounting-On or Accounting-Off from a NAS with no open sessions stayed in
  the store-and-forward queue forever, and every later accounting record
  waited behind it, so `radacct` stopped being written. Records already
  stuck in the queue are written once this version is running.

---

## [v1.8.0] - 2026-12-03

The **HA Node Foundation** release, phase 1 of the high availability epic
(#162). Each RADIUS node records its name, accounting and the authentication
log survive a database outage, and nodes can answer Status-Server health
checks.

> **Upgrade note:** start the backend first so its migration adds
> `node_name`, then the rest: `docker compose up -d backend` and then
> `docker compose up -d`. Set `RADIUS_STATUS_SECRET` in `.env` to enable
> Status-Server; it stays disabled without it.

### Added

- **Each RADIUS node records its name** (HA epic, #161). The new `NODE_NAME`
  setting (default `node-1`) is stored in `radacct.node_name` and
  `radpostauth.node_name`, and Active Sessions and the access log details
  show it. Rows written before this change have no node. The node name is
  not part of the authentication log integrity hash, so existing hashes stay
  valid. **Upgrade:** start the backend first so its migration adds the
  column, then the rest: `docker compose up -d backend` and then
  `docker compose up -d`; otherwise FreeRADIUS may write the new column
  before it exists.
- **Accounting and the authentication log survive a database outage**
  (HA epic, #152). FreeRADIUS queues `radacct` and `radpostauth` records on
  disk (`radius_buffer` volume) and a `buffered-sql` virtual server writes
  them to SQL, retrying every 10 seconds while the database is down. NAS
  accounting keeps being acknowledged during the outage and the backlog
  drains when the database returns. Records now reach Active Sessions and the
  access log a second or two after the packet. Credentials are never written
  to the queue. See `docs/deployment.md` §6.3.
- **Status-Server health checks** (HA epic, #153). With
  `RADIUS_STATUS_SECRET` set, each node answers Status-Server (RFC 5997) on
  UDP 18121 with its request counters, only for the monitoring network in
  `RADIUS_STATUS_CLIENT_NETWORK` (default `127.0.0.1/32`). Disabled while the
  secret is unset. See `docs/deployment.md` §6.1.

---

## [v1.7.0] - 2026-11-30

The **Accounting** release. FreeRADIUS writes accounting to `radacct` again,
so Active Sessions finally lists who is connected, with the NAS, the source
and the service of each session.

> **Upgrade note:** accounting starts after `radius-server` is recreated
> (`docker compose up -d`). Accounting received before the upgrade stays only
> in the FreeRADIUS `detail` files and is not imported.

### Fixed

- **RADIUS accounting is written to `radacct`**. The `sql` module defined
  accounting with FreeRADIUS 2.x keys (`accounting_start_query`, ...), which
  FreeRADIUS 3 ignores, so every Accounting-Request was answered but nothing
  was stored and Active Sessions was always empty. Accounting now uses the
  FreeRADIUS 3 format for `Start`, `Interim-Update`, `Stop` and
  `Accounting-On`/`Off`: times come from `Event-Timestamp` (or the server
  clock), missing numeric attributes default to 0, and a `Stop` or
  `Interim-Update` whose `Start` was lost still records the session.
  Sessions start appearing after the next `radius-server` restart; earlier
  accounting stays only in the FreeRADIUS `detail` files.

### Changed

- **Active Sessions shows what the NAS report.** Each session lists the user,
  the NAS name (from the NAS list, else its `NAS-Identifier`) and address,
  the source (`Calling-Station-Id`: the administrator's IP for device logins,
  the client MAC for network access), the service type and the start time.
  `GET /sessions/active` adds `nas_name`, `nasidentifier`, `servicetype`,
  `acctsessionid`, `acctuniqueid` and `acctupdatetime`, and now fills
  `session_time` and the octet counters. Disconnect is only offered for
  sessions that report a framed IP.

### Removed

- Stale `radius/dictionary.cambium` (`Cambium-Canopy-UserLevel` as attribute
  200). The RADIUS image never copied or mounted it; FreeRADIUS loads
  `backend/dictionaries/Cambium_450i` (`Motorola-Cambium-Canopy-UserLevel`,
  attribute 50), which is what Cambium devices expect.

---

## [v1.6.1] - 2026-11-29

The **Buffer Pool** patch. The MariaDB buffer pool can now grow with the
host, so Syslog message search stays fast as `syslog_events` grows.

> **Upgrade note:** optional. Set `MARIADB_INNODB_BUFFER_POOL_SIZE` (e.g.
> `4G`) in `.env` to use it; this restarts `radius-db` on the next
> `docker compose up`. Without it nothing changes.

### Added

- **Configurable MariaDB buffer pool** (#144). `MARIADB_INNODB_BUFFER_POOL_SIZE`
  in `.env` (e.g. `4G`) sets the InnoDB buffer pool of the `db` service;
  unset keeps the previous 128M default. With 6.85M syslog rows the 128M pool
  made Syslog message search take over a minute. Changing it restarts
  `radius-db`, so plan it for a maintenance window.

---

## [v1.6.0] - 2026-11-29

The **Syslog at Scale** release. Syslog ingestion no longer drops datagrams,
syslog queries stay fast at millions of rows, the hash chain is continuous,
and active admin sessions stay signed in.

> **Upgrade note:** admins sign in once more after upgrading, because tokens
> issued before this release cannot be refreshed.

### Fixed

- **Syslog forwarder batches for real** (#136). It used to send one HTTP
  request and one database commit per message from the UDP receive thread,
  so the socket was not read while waiting for the backend and the kernel
  dropped syslog datagrams. Events are now queued and sent by a separate
  thread when `BATCH_SIZE` events are queued or the oldest is
  `BATCH_TIMEOUT` seconds old. The UDP receive buffer is raised
  (`SOCKET_RCVBUF`, capped by the host's `net.core.rmem_max`).
- **Bounded syslog queue while the backend is down** (#136). The forwarder
  keeps at most `MAX_BUFFER` events (default 50,000), drops the oldest, and
  reports drops in its periodic summary.
- **Quieter logs** (#136). The forwarder logs a counter summary every
  `SUMMARY_INTERVAL` seconds instead of one line per message; the backend no
  longer logs successful `POST /syslog/ingest` calls; every container rotates
  its Docker logs (10 MB × 5 files).

- **Syslog queries no longer scan the whole table** (#136). Measured in
  production at 1.7M rows, the hash-chain worker spent ~26 s of every minute
  on a full scan, and the NAS status card and message search took ~29 s.
  New `syslog_events` indexes bring each to milliseconds:
  `(received_at, id)`, `(device_ip, received_at)` and a `hash(1)` prefix;
  the `severity` / `facility` indexes are dropped.

- **Syslog hash chain no longer restarts every minute** (#138). The hash
  worker started each 60 s run from `GENESIS_HASH`, so production held a
  new chain segment about every minute (~1,000 a day) and removing a whole
  segment could not be detected. Each run now continues from the last hashed
  event, in insertion (`id`) order, so late events are appended too. New
  `verify_syslog_chain` reports the first break; events hashed before this
  fix keep their segments (stored data is not rewritten). The per-batch
  "backfilled N records" log line moved to debug; the per-run total stays.

### Changed

- **Syslog list is limited to an 8-hour window** (#136). `GET /syslog`
  shows the last 8 hours by default and rejects longer ranges
  (`SYSLOG_QUERY_MAX_HOURS`). It pages with a cursor (`next_cursor`) instead
  of `offset`, and no longer returns `total`. The Syslog page shows the
  queried window and Newer / Older buttons instead of page numbers.

> **Upgrade note:** the backend applies the new syslog index migration on
> startup; do not also run `scripts.alembic upgrade head` by hand at the
> same time, or the two runs collide. The ALTER runs online
> (`ALGORITHM=INPLACE, LOCK=NONE`; ~40 s at 1.7M rows) and ingestion keeps
> working, but the backend answers only after it finishes.

### Added

- **Active sessions stay signed in** (#135). The UI refreshes the access
  token (`POST /auth/refresh`) while the admin is active, warns two minutes
  before an idle session expires ("Your session expires in 1:59"), and on
  expiry or any 401 asks for the password in a dialog over the current page:
  unsaved work is kept and the failed request is retried. Signing out from
  that dialog returns to the same page after the next login. Sessions still
  end after `ACCESS_TOKEN_EXPIRE_MINUTES` of inactivity (default 30) and at
  most `SESSION_MAX_HOURS` after sign-in (new, default 12, max 24). Refresh
  re-reads the admin, so disabled or deleted admins lose access on their
  next request. Tokens issued before this release cannot be refreshed:
  admins sign in once more after upgrading.
- `SYSLOG_MIN_SEVERITY` (e.g. `notice`) drops less severe syslog events in
  the forwarder. Disabled by default; meant as a safety net while devices are
  reconfigured. Compose also reads `SYSLOG_BATCH_SIZE` (default 200),
  `SYSLOG_BATCH_TIMEOUT` (default 2 s) and `SYSLOG_MAX_BUFFER` from `.env`.

---

## [v1.5.0] - 2026-11-24

The **NAS at Scale** release. The NAS page paginates and filters as the
inventory grows, and the header NTP indicator reports the real clock offset.

> **Upgrade note:** set `NTP_SERVER` (e.g. your NTP server's IP) in `.env`
> for the NTP indicator; without it the indicator shows "not configured".

### Added

- NAS page pagination and filters. `GET /nas` accepts optional `limit`
  (1-100), `offset`, and `nasname`, `shortname`, `type`, `description`
  filters (case-insensitive partial match, combined with AND and with
  `category_id`), and always returns `X-Total-Count`. Without `limit` it
  returns the full list as before, so the Groups, Access Policies and
  Dashboard views are unchanged. The secret is never filterable.
  `GET /nas-categories` adds `nas_count`. The NAS page has page sizes
  25/50/100, debounced field filters and one-click category buttons with
  counts ([#127](https://github.com/alexandervazquez98/ZeroRadius/issues/127)).

### Fixed

- The header NTP indicator was always red in Docker: it ran `chronyc` /
  `ntpq`, which are not in the backend image and cannot see the host daemon.
  The backend now measures the clock offset with one SNTP request to the new
  optional `NTP_SERVER` (`host` or `host:port`); `alert` when the offset
  exceeds 500 ms or the server gives no valid reply. Without `NTP_SERVER` the
  status is `configured: false` and the indicator is grey, not red
  ([#122](https://github.com/alexandervazquez98/ZeroRadius/issues/122)).
- `docs/api-reference.md` listed `/system/version` and `/system/health`,
  which do not exist; the real endpoints are `/` and `/health`.

---

## [v1.4.1] - 2026-11-24

The **Responsive Dashboard** release. The dashboard health checks no longer
freeze the backend, and the containers panel works again.

### Fixed

- The dashboard froze the whole backend: `/system/health/containers`,
  `/system/health/resources` and `/system/ntp-status` ran blocking calls
  (Docker API, psutil, subprocess) inside the single event loop, so every
  other request waited ~10 s while container stats were read, every 30 s
  while a dashboard was open. They now run in a worker thread; container
  stats are fetched in parallel and cached 10 s, with concurrent callers
  sharing one Docker query
  ([#128](https://github.com/alexandervazquez98/ZeroRadius/issues/128)).
- `/system/health/containers` returned 500 on every call and listed every
  container on the Docker host. It now returns 200 with only the containers
  of the ZeroRadius compose project (`COMPOSE_PROJECT_NAME` overrides the
  detected project)
  ([#121](https://github.com/alexandervazquez98/ZeroRadius/issues/121)).

---

## [v1.4.0] - 2026-11-24

The **Production Rollout** release. Everything merged since v1.3.4 and already
running in the first production deployment: NAS changes without restarting
RADIUS, bulk NAS import, MikroTik support, password reset and self-service
setup links, Access Policies bulk edit, syslog fixes, and RADIUS password
exposure fixes.

> **Upgrade note:** `radgroupcheck` rows with a `NAS-IP-Address` check are now
> enforced (see Security, #92). Audit those rows before upgrading. The Live Log
> Viewer requires `RADIUS_DEBUG=yes` on `radius-server` (see Changed).

### Added

- NAS changes no longer restart RADIUS. FreeRADIUS looks each NAS up in the
  `nas` table on its first packet (`radius/sites/dynamic-clients`) and caches
  it for `RADIUS_CLIENT_LIFETIME` seconds (default 60): a new NAS works at
  once; secret changes and deletes apply within the lifetime. Exact-IP rows win
  over CIDR rows, then the most specific CIDR. Hostname `nasname` rows are no
  longer matched. `RADIUS_DYNAMIC_CLIENT_NETWORK` limits which source networks
  are looked up.
- Bulk NAS import: `POST /nas/bulk/csv` (columns `nasname, shortname, secret,
  category, type, description`; category by name or `default_category_id`;
  `dry_run=true` validates without writing) and `GET /nas/bulk/template`,
  admin/superadmin only. An existing single `nasname` is updated; duplicates
  in the file or several existing rows with that `nasname` are row errors.
  Secrets never appear in errors or the audit entry. The NAS page has a
  "Bulk import (CSV)" section.
- Syslog partition maintenance: a daily backend job creates upcoming monthly
  `syslog_events` partitions and drops those older than
  `SYSLOG_RETENTION_MONTHS` (default 3).
- `GET /syslog/nas-status` and the "NAS not sending syslog" dashboard card:
  registered NAS with no syslog within `SYSLOG_SILENT_HOURS` (default 24).
- MikroTik support: ships the upstream `dictionary.mikrotik` (vendor 14988,
  `Mikrotik-Group`) and a new `NT-Password` type, stored as an NT hash, so one
  stored value serves PAP and MS-CHAP without cleartext
  ([#99](https://github.com/alexandervazquez98/ZeroRadius/issues/99),
  [#96](https://github.com/alexandervazquez98/ZeroRadius/issues/96), PR #106).
- Admin "Reset password" action: `POST /users/check/{id}/reset-password`
  (admin/superadmin) with a typed or generated password, shown once; audited
  as `PASSWORD_RESET` without the value (#101 part B, PR #107).
- Self-service password setup link: an admin generates a one-time URL
  (`/setup-password/<token>`, 72 h, single use) so the user sets their own
  password; the current password is blocked until the link is used, and the
  Users table shows the link status (#101 part C, PR #108).
- Access Policies bulk edit and bulk delete
  (`PATCH /access-policies/assignments/bulk`,
  `POST /access-policies/assignments/bulk-delete`), with one audit entry per
  row in the same transaction ([#97](https://github.com/alexandervazquez98/ZeroRadius/issues/97), PR #109).

### Changed

- `radius-server` no longer runs `freeradius -X` in production; the image
  default is `freeradius -f -l stdout`. `RADIUS_DEBUG=yes` now really enables
  debug mode, and the Live Log Viewer requires it (otherwise it shows an
  actionable message) ([#102](https://github.com/alexandervazquez98/ZeroRadius/issues/102), PR #103).

### Fixed

- Event times were shown in UTC instead of the browser's local time (syslog
  events, NAS last seen, audit, sessions), and the syslog date filters were
  compared against UTC as if they were local
  ([#123](https://github.com/alexandervazquez98/ZeroRadius/issues/123), PR #124).
- The NAS form silently prefixed every new NAS short name with `AP-`, and edit
  hid and re-added the prefix; the short name is now saved exactly as typed
  ([#125](https://github.com/alexandervazquez98/ZeroRadius/issues/125), PR #126).
- Editing an IP, MAC or segment access policy assignment returned 409 when the
  user had another active non-category row, and saving wiped `cir_id` and
  `nas_identifier` (PR #109).
- System Administrators page had no role field: every account created from the
  UI became `admin`, and a superadmin could not create another superadmin (or
  helpdesk/auditor/readonly accounts) without the API. The create and edit
  forms now have a role selector and the table shows each role. The API
  rejects unknown roles (422) and refuses to demote or deactivate the last
  active superadmin (400).
- Bulk NAS CSV import rejected files saved by Excel with a Spanish or other
  European locale, which use `;` as separator ("CSV missing required
  header(s)"). The header line now decides between `,` and `;`.
- Syslog forwarder stored words of the message text (usually the time, e.g.
  `17:52:31`) as `device_ip`, so `/syslog/nas-status` could never match a NAS.
  It now uses the UDP source address and parses RFC 3164, RFC 5424, Cisco IOS
  and MikroTik messages into `program` and `message`.
- MikroTik messages sent without `<PRI>` (RouterOS default) were stored with an
  empty `program` and severity 6. Topics now become `program` and set severity.
- Frontend nginx resolved the backend address only at startup. After the
  backend container was recreated (new IP), every `/api` call, login included,
  failed with 502 until the frontend was restarted. It now resolves `backend`
  at request time.

### Security
- RADIUS passwords (cleartext and hashes) were readable by any admin-panel
  role through `GET /users`, the Users table, the edit modal and the audit
  log. The API now returns `has_password` instead of the value, and audit
  entries store `***` ([#101](https://github.com/alexandervazquez98/ZeroRadius/issues/101),
  [#95](https://github.com/alexandervazquez98/ZeroRadius/issues/95), PR #104).
- Production RADIUS logs no longer contain decrypted PAP passwords, since
  debug mode is off by default (PR #103).
- Dictionary upload, rename, edit and delete accepted any active session,
  including `readonly`, and each one restarts RADIUS. They now require
  `admin` or `superadmin` (same as NAS management); the Dictionaries page
  hides those actions and the log panel for other roles.
- `POST /users/check`, `POST /users/reply` and `DELETE /users/reply/{id}` only
  required an active session, so `readonly` and `auditor` accounts could
  create RADIUS users and grant reply attributes (privileges). They now
  require `superadmin`, `admin` or `helpdesk`.
  The Users page now hides actions the role cannot use (Add User for
  `readonly`/`auditor`; edit, delete, reset password and JIT approval for
  everyone but `admin`/`superadmin`), and the create wizard shows the API
  error instead of failing silently.
- **Sign replies to signed requests with `Message-Authenticator`** (RFC 3579 §3.2).
  When an `Access-Request` carries `Message-Authenticator`, the
  `Access-Accept` and `Access-Reject` now carry a valid one too
  (`radius/default.conf`, `post-auth` and `Post-Auth-Type REJECT`).
  FreeRADIUS 3.2.3 only did this for EAP. MikroTik RouterOS (v6 and v7)
  drops unsigned replies to signed requests (`missing message auth,
  dropping`), so RADIUS login on MikroTik timed out even on
  `Access-Accept`. This is also the server-side Blast-RADIUS mitigation
  for NAS that sign their requests. NAS that do not sign (e.g. Cisco IOS
  PAP) receive unchanged replies. Locked by
  `radius-tests/test_radius_message_authenticator.py`.
- **Enforce `radgroupcheck` NAS-IP-Address rules** ([#92](https://github.com/alexandervazquez98/ZeroRadius/issues/92)).
  `radgroupcheck` rows whose `NAS-IP-Address` value does not match the
  incoming request now cause `Access-Reject` instead of
  `Access-Accept` with stripped reply attributes. The enforcement is
  performed by a new explicit unlang policy at
  `radius/policy.d/nas_huntgroup_enforcement`, wired into the
  `authorize` section of `radius/default.conf` after the second `-sql`
  pass and after `nas_based_authorization`. The first `-sql` pass
  (line 435) is byte-identical to its pre-change state — only
  invocation ordering around the second pass is affected. RADIUS
  protocol tests (`radius-tests/test_radius_huntgroup_enforcement.py`,
  marked `@pytest.mark.radius`) lock the four spec scenarios. **BREAKING
  CHANGE**: any production deployment with `radgroupcheck` rows whose
  check previously evaluated silently will start rejecting those
  authentications. Operators MUST audit their `radgroupcheck` rows
  before upgrading and confirm that each row represents real
  enforcement (not an informational/debug rule). The two reject paths
  are distinguished by `Reply-Message`:
  - `nas_based_authorization` → `Access denied: NAS not authorized for this user`
  - `nas_huntgroup_enforcement` → `Huntgroup check failed: NAS-IP-Address does not match group rule`

---

## [v1.3.4] - 2026-10-09

The **Radius Cert Cleanup** release. Closes the 2 issues opened in the post-v1.3.3 audit round and removes an embedded RSA private key from the public repo. Both PATCH per the project's SemVer policy.

### Fixed
- **Container startup chowned the developer's working tree** ([#85](https://github.com/alexandervazquez98/ZeroRadius/issues/85), [PR #90](https://github.com/alexandervazquez98/ZeroRadius/pull/90), 24cd314). The \`radius\` service bind-mounted \`./radius/certs\` into the container, the \`Dockerfile\` symlinked \`/etc/freeradius/certs\` onto \`/etc/raddb/certs\`, and the entrypoint's \`chown -R freerad:freerad \$CERT_DIR\` walked through the symlink onto the host tree. \`git checkout\` / \`git stash\` then failed with \`Permission denied\` on \`radius/certs/server.key\` after every \`docker compose up\`. Fix: replaced the host bind mount with a top-level named volume \`radius_certs\`, removed the \`/etc/freeradius/certs\` symlink in the \`Dockerfile\`, and made the entrypoint generate a self-signed cert pair in the volume when it's empty (the prior \`./radius/certs\` was load-bearing for the \`eap\` module). The backend service mounts the same volume read-only at \`/app/radius-certs\` so it can still serve the CA cert via \`/nas\`. Chown now operates only on container-internal storage — no host tree is touched. End-to-end verified against a Catalyst 3650 switch (\`Current privilege level is 15\` after \`Access-Accept\`).
- **RSA private key committed to the public repo** ([#88](https://github.com/alexandervazquez98/ZeroRadius/issues/88), same PR). \`radius/certs/{ca,server}.{pem,key}\` were tracked in git, exposing a valid 1679-byte RSA private key downloadable without authentication. \`git rm --cached\` untracks the three files; \`.gitignore\` now lists \`radius/certs/*\` with a \`!radius/certs/.gitkeep\` exception so the directory survives a fresh clone but the certs can never be re-tracked. \`backend/tests/unit/test_cert_init.py\` rewritten to drive the entrypoint's openssl invocation in \`tmp_path\` instead of asserting the working tree, removing the implicit dependency on tracked artifacts.

### Out of scope (tracked in #89)
- The key is still in git history since \`c0b1625\` — full history rewrite via \`git filter-repo\` is issue #89 and will land in a separate, coordinated PR with announcement to contributors.

---

## [v1.3.3] - 2026-10-09

The **Issues Triage Part 2** release. Closes the remaining 2 issues from the post-#73 audit. Both are PATCH per the project's SemVer policy.

### Fixed
- **\`/dictionary/upload\` could not install the Cisco dictionary** ([#76](https://github.com/alexandervazquez98/ZeroRadius/issues/76), [PR #86](https://github.com/alexandervazquez98/ZeroRadius/pull/86), 739f340). The vendor-ID collision check in \`dictionary_loader.py\` used a hard-coded list of ~15 "built-in" vendor IDs that approximated the upstream FreeRADIUS image. Because \`radius/Dockerfile\` deliberately removes most vendor dictionaries and keeps only Microsoft, the list was wrong: \`POST /dictionary/upload\` rejected \`dictionary.cisco\` with vendor 9 even though Cisco was not present in the running container. Two contradictory rejection messages pointed at a "built-in FreeRADIUS vendor" that didn't exist in the image. Replaced the static list with a dynamic lookup that asks the \`radius-server\` container which vendor dictionaries are actually loaded (cached for the process lifetime, with an accurate static fallback of just Microsoft 311 for unit-test mode). Also ships \`backend/dictionaries/dictionary.cisco\` (minimal: \`VENDOR Cisco 9\`, \`Cisco-AVPair 1 string\`) so \`shell:priv-lvl=15\` authorization works out of the box. The \`dictionaries/*\` gitignore rule was refined to whitelist the project-shipped file while keeping operator-specific custom dicts ignored.
- **Frontend TLS cert filenames diverged across three sources** ([#79](https://github.com/alexandervazquez98/ZeroRadius/issues/79), [PR #87](https://github.com/alexandervazquez98/ZeroRadius/pull/87), c794aa1). The names referenced by \`frontend/nginx.conf\` (\`nginx.crt\`/\`nginx.key\`) did not match the names produced by \`generate_certs.py\` (\`server.pem\`) and the entrypoint fallback (\`nginx.crt\`/\`nginx.key\`). Aligned all three sources to \`server.crt\`/\`server.key\`. Also fixed the hardcoded \`SERVER_IP = "192.168.1.35"\` in \`generate_certs.py\` with a 4-tier resolver (\`SERVER_IP\` env var → UDP-socket probe → \`gethostbyname\` → 127.0.0.1 fallback) so the cert SAN matches the actual host. Locked the full \`nginx.conf\` ↔ \`generate_certs.py\` ↔ \`docker-entrypoint.sh\` ↔ \`tests\` symmetry matrix with 20 regression tests (3 of which are run against unmodified \`main\` and fail on the unfixed code).

### Notes
- The two PRs that were "Queued for v1.3.3" in v1.3.2's release notes are closed with this release.

---

## [v1.3.2] - 2026-10-08

The **Issues Triage** release. 4 fixes from the post-`#73` audit:
3 bugs that blocked real deployments and 1 docs mass-fix. All bump PATCH
per the project's SemVer policy (`fix/` and `docs/` → PATCH).

### Fixed
- **RADIUS healthcheck was probing TCP against a UDP port** ([#74](https://github.com/alexandervazquez98/ZeroRadius/issues/74), [PR #81](https://github.com/alexandervazquez98/ZeroRadius/pull/81), 9523196). The Linux `radius` container was stuck `unhealthy` forever because `nc -z -w2 127.0.0.1 1812` defaults to a TCP probe; RADIUS auth binds UDP. Added `-u`. `radius-syslog` (which `depends_on: backend: condition: service_healthy`) was collateral damage. Locked the contract with a 3-test regression guard covering both `docker-compose.yml` and `docker-compose.linux.yml` (the latter uses `network_mode: host` for `radius`, so the port assertion skips that case).
- **First clean deploy entered an infinite restart loop** ([#75](https://github.com/alexandervazquez98/ZeroRadius/issues/75), [PR #82](https://github.com/alexandervazquez98/ZeroRadius/pull/82), 2afdf26). `database/init.sql` seeds every table but does not stamp `alembic_version`; the startup hook called `alembic upgrade head` which re-ran the whole chain against an already-populated schema and crashed with `Duplicate column 'zone_id'`. `run_pending_migrations()` now detects the empty / missing `alembic_version` and stamps at head instead of upgrading. The schema from `init.sql` already matches head; only the bookmark was missing. Ships a 6-test regression suite.
- **All documented API paths used a non-existent `/api/v1` prefix** ([#77](https://github.com/alexandervazquez98/ZeroRadius/issues/77), [PR #83](https://github.com/alexandervazquez98/ZeroRadius/pull/83), 87f4a93). 171 `/api/v1/` occurrences across 26 docs files, every `curl` example returning 404. Mass-`sed s|/api/v1/|/|g`; symmetric 171/171 insertion/deletion count confirms only path prefixes were touched. `docs/api-reference.md` front-matter updated to state the no-prefix contract. Locked with a 2-test regression guard (live OpenAPI + static docs walk).
- **Backend port 8000 was never published** ([#78](https://github.com/alexandervazquez98/ZeroRadius/issues/78), [PR #84](https://github.com/alexandervazquez98/ZeroRadius/pull/84), 9ed455e). `docker-compose.yml` `backend` service had no `ports:` mapping, so `curl localhost:8000/health` and the Swagger UI at `/docs` were unreachable from the operator's shell. Added `127.0.0.1:8000:8000` (loopback only — not exposed to the network). Docs aligned. Locked with 2 unit tests asserting the port is published AND bound to loopback (not `0.0.0.0`).

### Added
- `backend/scripts/alembic.py` ([#80](https://github.com/alexandervazquez98/ZeroRadius/issues/80), same PR as #75). The `docs/deployment.md` §6.4 upgrade instructions referenced `python -m scripts.alembic upgrade head` but the module did not exist. Thin wrapper that forwards every argument to `alembic.command.<subcommand>` so the operator only needs to remember one command form.
- `backend/dictionaries/dictionary.cisco` (PR #86, [issue #76](https://github.com/alexandervazquez98/ZeroRadius/issues/76)). Ships a minimal Cisco vendor dict (vendor 9, `Cisco-AVPair 1 string`) so `shell:priv-lvl=15` authorization works out of the box. The `dictionaries/*` gitignore rule was refined to whitelist this project-shipped file while keeping operator-specific custom dicts ignored. **Not included in this release** — #86 was opened after this release was tagged and is queued for v1.3.3.

---

## [v1.3.1] - 2026-10-08

The **AI-Ready Documentation** release. Zero code changes; the bump is on
the docs side per the project's SemVer policy (`docs/` → PATCH). See
[PR #73](https://github.com/alexandervazquez98/ZeroRadius/pull/73).

### Added
- **RADIUS vendor-specific test scenarios** — 16 new scenarios covering Cisco WLC, Dahua CCTV, Proxy-MAC, and generic IP devices. New `send_access_request_vendor()` helper in `radius-tests/conftest.py` supports `Called-Station-Id`, `NAS-Identifier`, `NAS-Port-Type`. Existing VSA tests hardened to work without the Cisco dictionary. (`feat(radius)`, 9e39084)
- Dahua added to the VSA vendor consistency validation (`backend/app/services/vsa_guard.py`).
- **AI-agent-ready documentation foundation** ([`docs/00-agent-quickstart.md`](docs/00-agent-quickstart.md)) — clone → env → deploy → smoke-test → full pyramid in <10 minutes, with deterministic commands and expected output patterns. The agent contract is documented in the frontmatter of every foundational doc.

### Changed
- **Documentation overhaul** ([PR #73](https://github.com/alexandervazquez98/ZeroRadius/pull/73), 44 files, +4712 / −661 lines, 0 code changes):
  - `README.md` — badge v1.2.0 → v1.3.1; complete docs index; deploy quickstart.
  - `CHANGELOG.md` — full Keep-a-Changelog format (formerly truncated at v1.1.1).
  - `AGENTS.md` — removed dead `zero-radius-diagnose` reference; aligned with `.atl/skill-registry.md`.
  - [`docs/architecture.md`](docs/architecture.md) — five-container topology with Mermaid diagrams, full data model, process-level host layout, symptom→doc lookup table.
  - [`docs/deployment.md`](docs/deployment.md) — three compose files (main / test / Linux override); canonical env-var catalog (12 vars); secrets generation; TLS cert lifecycle; troubleshooting matrix.
  - [`docs/testing.md`](docs/testing.md) — AI-ready commands per layer (Vitest + pytest + pyrad + Playwright); markers reference; RADIUS precondition probe env vars.
  - [`docs/database.md`](docs/database.md) — full schema reference (RADIUS standard + ZeroRadius domain + `nas_cidr_ranges` view); Alembic migration chain; common queries.
  - [`docs/security-coverage.md`](docs/security-coverage.md) — OWASP Top 10:2021 threat catalog (A01–A10), each mapped to controls and integration tests.
  - [`docs/api-reference.md`](docs/api-reference.md) — endpoint index grouped by domain, with pagination and error shapes.
  - **Per-module docs** under `docs/modules/`: `access-policies`, `device-registry`, `network-segments`, `nas-categories`, `circuits`, `dictionaries`, `admin-users`, `syslog-dashboard`, `audit`, `rate-limiting`.
  - **Simulation recipes** under `docs/simulation/`: `00-overview` (framework) and `01..07` (basic Access-Request, VSA vendor scenarios, Cambium proxy baseline, network segments precedence, Access Policies resolution, circuits & bandwidth, JIT break-glass).
  - [`docs/06-cir-configuration-manual.md`](docs/06-cir-configuration-manual.md) — rewritten as a **legacy pointer** (HTML-comment-preserved v1.2.0 text inside) because the CIR / Privilege Map content was unified into the Access Policies module in v1.3.0.

### Removed
- Six tracked one-off debug scripts in `scripts/` (`check_hash.py`, `eapol_test.conf`, `test_mac.sh`, `test_mac_wrong.sh`, `test_mac_user.sql`, `test_groups_modal.py`) — untracked via `git rm --cached` (files retained on disk for historical reuse). New `scripts/` `.gitignore` rule with pointer to [`docs/simulation/00-overview.md` § 5](docs/simulation/00-overview.md#5-local-debug-scripts).
- Inconsistent terminology: `Privilege Map` → `Access Policies`; `/privilege-map` → `/access-policies`; `user_nas_privilege_map` → `access_policy_assignments` (renamed via Alembic migration `c0123d4`); stale references to the removed IAM module.

### Fixed
- Test: removed obsolete `test_category_reassign.py` (covered by the new CIR model tests).

---

## [v1.3.0] - 2026-04-25

The **Access Policies** consolidation release. CIR management and Privilege Map
merge into a single unified module with deterministic precedence rules, bulk
reassignment, category membership guard, and a CIR (circuit) model with
explicit resolution endpoint.

### Added
- **CIR model & resolution endpoint** (`feat(circuits)` e614aec). New `Circuit` table, dedicated management workflow, `/circuits/resolve` preview endpoint with `BandwidthProfile` association.
- **Access Policies** — single unified module replacing Privilege Map + CIR Manager (`feat(access-policies)` b34c5b1, PR #59). Three tabs in the UI: `AssignmentsTab`, `BandwidthProfilesTab`, `PreviewTab`.
- **Bulk category reassignment** for AccessPolicyAssignment (`feat(access-policies)` 3050091, PR #68).
- **Category membership guard** for AccessPolicyAssignment creation (`feat(access-policies)` 4a86284); wired into the router with `validate_category_membership` (cc6fd9c, bde396b, c2162a4).
- **`category_id` query filter** on `GET /nas` (`feat(api)` 3b98b49).
- **`cir_id` in assignment schema** so CIR ↔ AccessPolicy binding is explicit (`feat(circuits)` 77fcc8c).
- **Auto-migration + runtime schema validation** on backend startup (`feat(db)` 1c611e9, PR #62). Also added by 415546f for syslog-compliance.

### Fixed
- **Race condition & duplicate assignments** in category guard (`fix(access-policies)` cc6fd9c).
- **`nas.category_id` index + ordering + validation** for predictable filter behaviour (`fix(nas)` a4729cb).
- **CIR resolution correctness**: multiple test failures resolved (35f6194, c4fb94e).
- **`/resolve` route ordering** to avoid collision with `/{circuit_id}` (77fcc8c).
- **`cir_id` allowed to be null** for assignments (`fix(circuits)` 5b6fe0e).
- **Test criticality values** — corrected from deprecated `medium` to `standard` (e201728).
- Reverted a duplicate of the bulk-reassign commit (9407ba5).

### Removed
- `test_category_reassign.py` (7efe6e8 — superseded by CIR model tests).

---

## [v1.2.0] - 2026-04-24

The **security hardening + device registry + CIR foundation** release.
The Privilege Map → Access Policies path starts here with the native SQL-Group
hydration work and the removal of the obsolete IAM module.

### Added

#### Security hardening (three phases)
- **Phase 1** (`feat(security)` #35): JWT hardening, account lockout, CORS, security headers.
- **Phase 2** (`feat(security)` #38): rate limiting + critical IAM-NAC auth vulnerability fix.
- **Phase 3** (`feat(security)` #39, A01–A10): path traversal protections, role-based authorization, auth hardening, upload validation, audit checks. Adds eight dedicated security tests under `backend/tests/integration/test_security_*.py`.

#### Device registry (new)
- `DeviceRegistry` model with category resolution (`feat(device-registry)`).
- Bulk XLSX/CSV template with Categories sheet (`feat(device-registry)`) — later stabilised to CSV with category_id and MAC formats (`fix(device-registry)` x4 commits).
- Bulk stats endpoint.
- UI tab consolidated NAS Devices and Device Registry (`feat(ui)`).

#### CIR (foundation)
- Dedicated CIR management workflow (`feat(cir)` x2).
- `Calling-Station-Id` (MAC) support + security hardening (`feat(cir)`).

#### RADIUS
- **Auto-initialize certificates** on container startup (`feat(radius)` #33).
- Strict MAC isolation in authorization SQL queries (`fix(radius)`).
- Native SQL-Group hydration support (`refactor(radius)`, `fix(radius)` x8) — dynamic group attribute injection via `rlm_sql`.

#### Syslog
- High-load + system health dashboard (`feat`).
- ISO 27001 audit-trail compliance (`feat(security)`).
- Message filter + partial matching (`feat(syslog)`).

#### Other features
- **RADIUS groups management UI** with full CRUD (`feat(groups)` #29).
- **Searchable comboboxes** for vendor/dictionary selection and attribute selection (`feat(groups)` #30, #31).
- **NAS CA certificate download** button + cert verification enablement (`feat(nas)`).
- **Mount `radius-certs`** for the CA certificate download endpoint (`feat`).
- **Structured JSON logging, Error Boundaries, toast system** (`feat(phase2-g1)` #54).
- **Alembic** setup with the `network_segments` migration (`feat(alembic)`).
- **Cross-platform Docker Compose** with auto-detect Linux host networking (`feat(infra)`).
- **Local-first test workflow** (`feat(testing)`).

### Fixed
- **118 fix commits** in this release. Highlights (by area):
  - `fix(radius)` (28): UserLevel variants, attribute recognition, dynamic group attr handling, native hydration logical flow, env-based hydration toggle, `nas_based_authorization` aligned with the renamed `access_policy_assignments` table.
  - `fix(backend)` (18): linter strictness, FastAPI typing, import ordering.
  - `fix(device-registry)` (5): reject example/template rows in bulk import; CSV-over-XLSX template; remove serial_number.
  - `fix(nas)` (5): cascade nas IP updates to access_policy_assignments; reject hostnames in NAS names.
  - `fix(iam-nac)` (6): superseded by the IAM removal refactor (see Removed).
  - `fix(syslog)`, `fix(security)`, `fix(system)`, `fix(network-segments)`, `fix(alembic)`, `fix(certs)`, `fix(docker)`.
- MariaDB healthcheck spam resolved (`fix(db)`).
- `refactor(cir)`: future-annotations import removed (pydantic compatibility).

### Changed (refactors)
- **Native SQL-Group hydration** made the default path (`refactor(radius)`).
- **Removed obsolete IAM module**; rescued JIT access (`refactor`).
- **Simplified Policies page** — Macros tab removed; only RADIUS groups CRUD remains (`refactor(groups)` #30).
- **Privilege Map / CIR Manager extracted into a shared `privilege` service**; schemas cleaned; UI formats MACs canonically (`refactor(cir)`).
- Removed legacy group assignments in favor of access policies (`refactor(ui)`).

### Security
- All A01–A10 threats now have at least one regression test (phase 3 hardening).
- Rate limiting enabled by default for all auth and write endpoints.
- Native SQL-Group hydration disables previously-needed dynamic attribute injection logic, reducing attack surface.

---

## [v1.1.1] - 2026-03-29

### Added
- English-native master repository pitch (`README.md`).
- [`docs/01-nas-provisioning.md`](docs/01-nas-provisioning.md): user manual with NAS creation and Huntgroup Mermaid.js routing diagram.
- [`docs/02-iso27001-privilege-map.md`](docs/02-iso27001-privilege-map.md): security authorization flow for NAS-based Privilege Maps with ISO 27001 constraints.
- [`docs/03-jit-break-glass.md`](docs/03-jit-break-glass.md): complete sequence diagram defining the JIT Break-Glass operator request, execution, and expiration.

[Unreleased]: https://github.com/alexandervazquez98/ZeroRadius/compare/v1.10.2...HEAD
[v1.10.2]: https://github.com/alexandervazquez98/ZeroRadius/compare/v1.10.1...v1.10.2
[v1.10.1]: https://github.com/alexandervazquez98/ZeroRadius/compare/v1.10.0...v1.10.1
[v1.10.0]: https://github.com/alexandervazquez98/ZeroRadius/compare/v1.9.0...v1.10.0
[v1.9.0]: https://github.com/alexandervazquez98/ZeroRadius/compare/v1.8.2...v1.9.0
[v1.8.2]: https://github.com/alexandervazquez98/ZeroRadius/compare/v1.8.1...v1.8.2
[v1.8.1]: https://github.com/alexandervazquez98/ZeroRadius/compare/v1.8.0...v1.8.1
[v1.8.0]: https://github.com/alexandervazquez98/ZeroRadius/compare/v1.7.0...v1.8.0
[v1.7.0]: https://github.com/alexandervazquez98/ZeroRadius/compare/v1.6.1...v1.7.0
[v1.6.1]: https://github.com/alexandervazquez98/ZeroRadius/compare/v1.6.0...v1.6.1
[v1.6.0]: https://github.com/alexandervazquez98/ZeroRadius/compare/v1.5.0...v1.6.0
[v1.5.0]: https://github.com/alexandervazquez98/ZeroRadius/compare/v1.4.1...v1.5.0
[v1.4.1]: https://github.com/alexandervazquez98/ZeroRadius/compare/v1.4.0...v1.4.1
[v1.4.0]: https://github.com/alexandervazquez98/ZeroRadius/compare/v1.3.4...v1.4.0
[v1.3.4]: https://github.com/alexandervazquez98/ZeroRadius/compare/v1.3.3...v1.3.4
[v1.3.3]: https://github.com/alexandervazquez98/ZeroRadius/compare/v1.3.2...v1.3.3
[v1.3.2]: https://github.com/alexandervazquez98/ZeroRadius/compare/v1.3.1...v1.3.2
[v1.3.1]: https://github.com/alexandervazquez98/ZeroRadius/compare/v1.3.0...v1.3.1
[v1.3.0]: https://github.com/alexandervazquez98/ZeroRadius/compare/v1.2.0...v1.3.0
[v1.2.0]: https://github.com/alexandervazquez98/ZeroRadius/compare/v1.1.1...v1.2.0
[v1.1.1]: https://github.com/alexandervazquez98/ZeroRadius/releases/tag/v1.1.1
