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
| Result of the last runs | panel header, **Backup** indicator | after every run |

The service runs only on the primary. A replica promoted with `promote.sh`
starts it with `./scripts/start.sh up -d --no-recreate` (see [ha-runbook.md](ha-runbook.md)).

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

### Restore on a new server

Install ZeroRadius on the new server with the same `.env` (same database
passwords), start the database (`./scripts/start.sh up -d db`), mount the backup
directory, then run the restore as above.

## When something fails

| Message | Meaning | Do |
|---|---|---|
| Panel: `no backup recorded` | the `backup` service never ran | `./scripts/start.sh up -d backup`, check `docker logs radius-backup` |
| Panel: `last full backup failed: …` | the nightly backup failed (shown error) | fix it (space, mount, database), then run a backup now |
| Panel: `last successful full backup is older than 26 h` | no nightly backup succeeded recently (service stopped, or failing) | `docker logs radius-backup` |
| Panel: `binlog copy failed: …` | binlogs are not being archived | check the mount; until fixed, point-in-time restores stop at the last copy |
| Panel: `binlogs not copied for more than 30 min` | the service is not running or stuck | `docker ps`, `docker logs radius-backup` |
| `no full backup finished before …` | the time is older than every kept backup | pick a later time |
| `the archive has a gap` | a binlog the restore needs is missing | restore without `--to`, or to a time before the gap from an older backup |
| `did not become healthy` | the database did not start on the restored files | `docker logs radius-db`; run the restore again |
| `replaying the binlogs failed` | a binlog could not be applied | the database holds the full backup plus part of the binlogs; run the restore again with an earlier `--to` |
