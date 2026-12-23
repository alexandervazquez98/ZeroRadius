# Backup runbook: nightly backups and point-in-time recovery

A replica is not a backup: a wrong `DELETE` or a corrupted table reaches every
replica within seconds. The `backup` service keeps independent copies of the
primary's database, and `scripts/backup/restore.sh` brings the database back
to any minute those copies cover. How backups fit with replicas and failover:
[HA guide](ha-guide.md).

| What | Where | When |
|---|---|---|
| Full backup (`mariadb-backup`, gzipped stream) | `BACKUP_DIR/full/<UTC time>.mbstream.gz` | daily at `BACKUP_TIME`, and at first start |
| Binary logs (every change since) | `BACKUP_DIR/binlogs/` | every `BACKUP_BINLOG_INTERVAL` seconds |
| Server files: `.env`, certificates, configuration history ([below](#server-files)) | the database, encrypted | daily after `BACKUP_TIME`, when they changed |
| Result of the last runs | panel header, **Backup** indicator | after every run |

The service runs on the primary and, when you enable it, on each replica
("Backups on a replica" below). A replica promoted with `promote.sh` starts it
with `./scripts/start.sh up -d --no-recreate` (see [ha-runbook.md](ha-runbook.md)).

## Set it up

1. **Mount a directory from another machine** (NAS or file server) on the
   primary, for example over NFS or SMB, and make it mount at boot. A backup on
   the server's own disk is lost with the server.

   ```bash
   sudo mount -t nfs backup-nas.example.net:/export/zeroradius /mnt/zr-backups
   ```

2. **Point the service at it** in `.env`:

   | Setting | Default | Meaning |
   |---|---|---|
   | `BACKUP_DIR` | `./backups` | host directory for the backups (the mount) |
   | `BACKUP_TIME` | `02:30` | daily full backup, `HH:MM` in UTC |
   | `BACKUP_RETENTION_DAYS` | `7` | full backups kept; the newest is never deleted |
   | `BACKUP_BINLOG_INTERVAL` | `300` | seconds between binlog copies: the most you lose if the primary's disk is lost |
   | `BACKUP_MAX_AGE_HOURS` | `26` | panel alert when the last successful full backup is older |
   | `BACKUP_BINLOG_MAX_AGE_MINUTES` | `30` | panel alert when binlogs were not copied for longer |

3. Start it: `./scripts/start.sh up -d backup`. The first full backup runs
   right away when `BACKUP_DIR/full` is empty:

   ```bash
   docker logs radius-backup
   # Full backup done: 20261205T023000Z.mbstream.gz.
   ```

The server deletes its own binlogs after `DB_BINLOG_EXPIRE_DAYS` (default 7);
the archive copies them long before that. If archiving stays broken for longer,
point-in-time restores have a gap, which is why the panel alerts after
`BACKUP_BINLOG_MAX_AGE_MINUTES`. Archived binlogs are deleted from `BACKUP_DIR`
together with the full backups they belong to.

A full backup does not start when the directory has no room for one like the
last: the database may be on the same disk. It fails with `not enough free
space`, and the panel warns earlier, below twice the size of the last one.

## Backups on a replica

A replica has the whole database, so it can take its own backups on its own
disk (#335). Nothing is copied between the servers: losing the primary, or
its backups, leaves those of the replica untouched, and the other way round.

1. Update the primary first, then the replica, as with any release.
2. In the replica's `.env`, add the profile (with a comma after any other one)
   and, if you want, its own time and retention from the table above. Never
   point two nodes at the same `BACKUP_DIR`: the second one refuses to run:

   ```bash
   COMPOSE_PROFILES=replica-backup
   BACKUP_TIME=04:30
   BACKUP_RETENTION_DAYS=7
   ```

3. Run `./scripts/start.sh up -d` on the replica. It recreates `radius`, so
   the site's NAS need another RADIUS server for about a minute. The first
   full backup starts right away.
4. The **Backup** column of the **Nodes** page shows its last full backup.

Plan the disk: one full backup per day of retention, plus the binlogs, plus
the database itself.

To stop, remove the profile, run `./scripts/start.sh up -d` again and
`docker rm -f radius-backup`. The files stay in `BACKUP_DIR`.

**What it does not cover.** The backups of a replica are as current as its
replication: the panel alerts when it falls more than
`BACKUP_BINLOG_MAX_AGE_MINUTES` behind. They hold the database only, not
`.env`: without its keys the encrypted credentials cannot be read, so keep a
copy of `.env` somewhere safe. Someone with access to both servers can delete
both sets: a third copy elsewhere is still a good idea.

**After a reseed** (`join-replica.sh --reseed`) the database starts a new
binlog sequence. The earlier backups move to
`BACKUP_DIR/before-reseed-<time>/`, a new full backup starts, and that folder
is deleted after `BACKUP_RETENTION_DAYS`. Until then you can restore from it
with `--backup-dir`.

## Server files

The database backup does not hold the keys and files of the server. Without
`ZR_VAULT_KEY`, for example, the device credentials in a restored database
cannot be read. The primary keeps an **encrypted copy** of them in the database,
so replication and the backups of every node carry it:

- `.env`, `docker-compose.override.yml`, `certs/`, `config/oxidized-ssh/` and
  `backend/dictionaries/`;
- the RADIUS certificates and the configuration history of Oxidized (volumes).

**Set it up:** as superadmin, open **Nodes** → *Server files copy* → **Create
recovery key**, and store the key **outside the servers**, for example in a
password manager. It is shown once. The server keeps only the half that
encrypts: neither the database nor a backup can open the copy, and **without the
recovery key nobody can**. The first copy is made within a few minutes.

- A copy is stored only when something changed; the newest 7 are kept.
- **Replace recovery key** makes the next copies need the new key. The earlier
  ones still need the previous key, so keep both for a week or more.
- A copy larger than `SERVER_FILES_MAX_MB` (default `50`) is not stored and the
  panel says so.
- The panel warns while there is no recovery key, when a copy fails and when
  the files were not checked for `BACKUP_MAX_AGE_HOURS`.
- Files outside these paths are not copied, e.g. an `OXIDIZED_SSH_DIR` elsewhere.
- Copy now: `docker exec radius-backup zr-backup.sh files`.

To recover them, see ["Recover the server files"](#recover-the-server-files).

## Check it

- The **Backup** indicator in the panel header is green when the last full
  backup and the last binlog copy succeeded and are recent, red otherwise;
  its tooltip says why.
- The **bell** next to it (#197) counts unread notifications. The primary's
  backend checks the backup state every minute and adds one notification per
  finished full backup (`info` "Full backup completed" with start, end,
  duration and size, or `error` "Full backup failed" with the error) and one
  `warning` "Backup alert" each time the indicator turns red. Staying red adds
  no more. **Mark as read** acknowledges a notification for every admin and
  records who and when; **Mark all as read** acknowledges all of them. The
  first check after an upgrade also reports the last full backup already on
  record.
- `full.json` in the state directory records each full backup's
  `started_at`, `finished_at`, `duration_seconds` and `size_bytes` (#197).
- While a full backup runs (#194) the indicator is **blue** and its tooltip
  says how far it is, for example `Full backup running: 40 %, about 4 min
  left` (`finishing` once the stream reaches the data size). The log shows a
  line every 10 %, for example `Full backup 40 % (ETA 4 min)`, and the state
  directory holds `full.progress.json` (`started_at`, `updated_at`,
  `bytes_done`, `bytes_total`, `percent`, `eta_seconds`), removed when the run
  ends. The total is the size of the data directory without the binlogs,
  the redo log (`ib_logfile*`) and the temporary tablespace (`ibtmp*`), and
  the ETA comes from the average rate so far, so both are estimates. The
  panel ignores a progress file not updated for 10 minutes (left by a
  stopped service); binlog copies have no progress.
- The **Nodes** page (#335) shows for each node that takes backups the age and
  size of the last full one, and in its details the last binlog copy and the
  free space. A problem adds one `warning` "Backup alert on `<node>`". It does
  not change the node's status color. The detail of an error is in
  `docker logs radius-backup` on that node.
- Run a backup now: `docker exec radius-backup bash /usr/local/bin/zr-backup.sh full`
  (or `binlogs`). A run started while the service is busy waits for it.

## Restore to a point in time

Restoring **replaces the database** of the node and stops RADIUS, the panel
and syslog ingest while it runs (minutes for a small database).

1. **Pick the time**, in UTC, just before the mistake, e.g. a `DELETE` run at
   14:31:20 → `2026-12-05 14:31`. Changes in the minute you give are kept up
   to that second (`14:31` means 14:31:00).
2. **See the plan** (changes nothing):

   ```bash
   ./scripts/backup/restore.sh --to "2026-12-05 14:31"
   # Restore plan for radius-db:
   #   Full backup:  20261205T023000Z.mbstream.gz (finished 2026-12-05 02:31:12 UTC)
   #   Replay up to: 2026-12-05 14:31:00 UTC
   #   Binlogs:      148 archived, last written 2026-12-05 14:35:02 UTC
   ```

   The newest full backup *finished* before that time is used. The archive
   must reach past the time you give (`last written`); changes after the last
   archived binlog are not in the backup, and the plan warns when the archive
   ends before your time.
3. **Restore**:

   ```bash
   ./scripts/backup/restore.sh --to "2026-12-05 14:31" --yes
   ```

   It checks the backup and the binlog archive first and stops before changing
   anything if they do not fit (for example a missing binlog). Then it stops
   the services that write (if one does not stop, it starts the others again
   and stops), replaces the database files, starts the database, replays the
   binlogs up to that time and starts the services again.
4. **On an HA primary, reseed every replica**: they hold changes the restored
   primary no longer has.

   ```bash
   ./scripts/ha/join-replica.sh --reseed    # on each replica
   ```

Without `--to`, the restore uses the newest full backup and every archived
binlog: the latest state the backup has.

The restored server starts a new binlog sequence, so the backups taken before
the restore (full backups and binlogs, one timeline) are moved together to
`BACKUP_DIR/before-restore-<time>/`, and the backup service takes a new full
backup right away. That folder has the same layout, so you can still restore
from the old timeline, e.g. to undo the restore:

```bash
./scripts/backup/restore.sh --backup-dir /mnt/zr-backups/before-restore-20261205T143502Z --to "2026-12-05 14:33" --yes
```

Retention does not touch that folder: delete it once you no longer need it.

### Restore from a replica when the primary is lost

A replica refuses to restore, because a restored database cannot go on
replicating. Promote it first:

```bash
./scripts/ha/promote.sh                                        # docs/ha-runbook.md, "Fail over"
./scripts/backup/restore-files.sh --apply                      # keys and files of the lost primary
./scripts/backup/restore.sh --to "2026-12-05 14:31"            # the plan
./scripts/backup/restore.sh --to "2026-12-05 14:31" --yes
./scripts/start.sh up -d --no-recreate                         # panel, backend and backups
```

Restore only to go back in time or when its data is damaged: a promoted
replica already has the latest data it received.

### Recover the server files

`scripts/backup/restore-files.sh` asks for the recovery key. Without `--apply` it
only decrypts the newest copy to a directory (`--list` shows the others, `--copy ID`
picks one).

**On a promoted replica**, after `promote.sh` and before starting the panel:

```bash
./scripts/backup/restore-files.sh --apply
./scripts/start.sh up -d --no-recreate
```

It adds to `.env` the settings this node lacks, such as `ZR_VAULT_KEY`, except
those of each node (name, role, addresses, backups, profiles), and recovers the
missing certificates and the configuration history. It never replaces a file or
a setting that exists: it lists the ones that differ, for you to decide.

**On a new server**, read them from the backups, because the `.env` that opens the
database is one of the files to recover:

```bash
./scripts/backup/restore-files.sh --from-backup /mnt/zr-backups --apply
```

Check `NODE_NAME`, `BACKUP_DIR` and the addresses in the recovered `.env`. This
needs free disk space for the whole database, for a few minutes. The copy is the
one the newest full backup holds, so a recovery key just created needs the next
full backup.

The decrypted directory holds passwords: delete it when you finish.

### Restore on a new server

Install ZeroRadius on the new server with the same `.env` (same database
passwords; recover it as shown above if it was lost), start the database (`./scripts/start.sh up -d db`), mount the backup
directory, then run the restore as above.

## When something fails

| Message | Meaning | Do |
|---|---|---|
| Panel: `no recovery key: the server files are not copied` | the encrypted copy is not set up | create the key ("Server files") |
| Panel: *Server files copy* `the last copy failed: …` | shown error; retried every hour | fix it, then `docker exec radius-backup zr-backup.sh files` |
| Panel: `no backup recorded` | the `backup` service never ran | `./scripts/start.sh up -d backup`, check `docker logs radius-backup` |
| Panel: `last full backup failed: …` | the nightly backup failed (shown error) | fix it (space, mount, database), then run a backup now |
| Panel: `last successful full backup is older than 26 h` | no nightly backup succeeded recently (service stopped, or failing) | `docker logs radius-backup` |
| Panel: `binlog copy failed: …` | binlogs are not being archived | check the mount; until fixed, point-in-time restores stop at the last copy |
| Panel: `binlogs not copied for more than 30 min` | the service is not running or stuck | `docker ps`, `docker logs radius-backup` |
| Panel: `last full backup failed: not enough free space …` | no room for one more full backup | free space or lower `BACKUP_RETENTION_DAYS`, then run a backup now |
| Nodes: `replication is … behind`, `replication state unknown` | the replica's backups hold old data | `./scripts/ha/replication-status.sh` on that node |
| `this node is a replica: a restored database cannot go on replicating` | the node was not promoted | promote it first, or restore on the primary |
| `the backup directory holds the backups of another node` | two nodes share `BACKUP_DIR`, or this server replaced that node | give each node its own directory; only if it replaced the node, delete `.sequence` in the directory |
| `no full backup finished before …` | the time is older than every kept backup | pick a later time |
| `the archive has a gap` | a binlog the restore needs is missing | restore without `--to`, or to a time before the gap from an older backup |
| `did not become healthy` | the database did not start on the restored files | `docker logs radius-db`; run the restore again |
| `replaying the binlogs failed` | a binlog could not be applied | the database holds the full backup plus part of the binlogs; run the restore again with an earlier `--to` |
