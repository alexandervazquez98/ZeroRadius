# Upgrade runbook: releasing to the primary and the replicas

A checklist for applying a release in production. The guides explain how the
pieces work ([deployment.md](deployment.md) §6.5,
[ha-guide.md](ha-guide.md) "The staged update, end to end"). This page is the
order to run them in and what to check before and after each step.

Every command runs on the node named in the step, from its checkout
(`~/zeroradius` below), as the operator who is in the `docker` group.

## 0. Before you start

- **Read the release notes** of every release between the version each node
  runs and the target, not only the last one (a replica can be several
  releases behind). Look for:
  - an **Upgrade note**: migrations, services to rebuild, settings to add;
  - a `**Replica-incompatible:**` line: replicas of that release are updated
    by hand ([ha-guide.md](ha-guide.md) "Manual replica update").
- **Leave `.env` alone** unless an Upgrade note asks for a new setting. A
  changed `.env` makes compose recreate `radius-db` on the next `up`, which
  cuts RADIUS from the database for a few seconds. Plan that separately.
- **Pick a window** with little RADIUS traffic. Each node cuts RADIUS for a
  few seconds while `radius-server` is recreated.

## 1. Primary: checks before the deploy

```bash
cd ~/zeroradius
git status --short --untracked-files=no      # must print nothing
git log --oneline -1                         # the version running now
docker ps --format '{{.Names}} {{.Status}}'  # all up; backend and db healthy
df -h /                                      # room for the build and the dump
docker exec radius-backend python -m scripts.alembic current
```

On the **Nodes** page: every node green, replicas with a small replication
lag and an empty queue.

**Find how this stack was started.** `deploy.sh` must use the same compose
files, or the services it recreates lose what the other files add:

```bash
docker inspect -f '{{index .Config.Labels "com.docker.compose.project.config_files"}}' \
  radius-backend radius-db
```

| The label lists | Use |
|---|---|
| `docker-compose.yml,docker-compose.linux.yml` | the default (`bash scripts/start.sh`) |
| `docker-compose.yml,docker-compose.override.yml` | `DEPLOY_COMPOSE="docker compose"` |
| other files | `DEPLOY_COMPOSE="docker compose -f <file> -f <file> ..."`, in that order |

An untracked `docker-compose.override.yml` (for example the one that
publishes MariaDB to the replicas) is loaded only by a plain `docker compose`:
`scripts/start.sh` passes its files with `-f` and leaves it out. Starting such
a primary with the default would drop that port and stop replication.

`deploy.sh` checks this (#384): when the files of its command differ from the
label of any running container, it stops before changing anything, also in
`--dry-run`, and prints both lists and the `DEPLOY_COMPOSE` value to use. The
order of the files counts. `DEPLOY_ALLOW_COMPOSE_CHANGE=1` deploys a deliberate
change. A container that compose did not recreate keeps its old label (for
example `radius-db` after a change of files, or after a promotion with
`--no-recreate`), so the containers can show different lists. Choose the one your
server should have and set it in `DEPLOY_COMPOSE`: it continues with a warning
that names the other containers. The default command stops in that case.

## 2. Primary: plan and deploy

```bash
export DEPLOY_COMPOSE="docker compose"       # from step 1
scripts/deploy/deploy.sh --dry-run vX.Y.Z    # plan only, changes nothing
```

Check the plan: the version change, whether there is a migration and where
the dump goes, and `replicas: manual update required` if the release is
flagged.

Run the deploy so a dropped SSH session cannot interrupt it (an interrupted
deploy rolls back):

```bash
mkdir -p ~/zr-deploy-backups
nohup setsid scripts/deploy/deploy.sh --yes vX.Y.Z \
  > ~/zr-deploy-backups/deploy-vX.Y.Z.log 2>&1 < /dev/null &
tail -f ~/zr-deploy-backups/deploy-vX.Y.Z.log   # Ctrl-C stops tail, not the deploy
```

(`tmux` works as well.) The last line is the result: `RESULT: deployed`,
`RESULT: rolled_back ...` (the failed check is named; the previous release is
running again), `RESULT: rolled_back_unhealthy ...` (the previous release was
restored but a check still fails: fix what `still failing:` names now) or
`RESULT: failed ...` (read the lines above it).

**First time only.** A checkout older than v1.13.0 has no
`scripts/deploy/deploy.sh`. Run the script from a copy of the target tag and
point it at the checkout:

```bash
git -C ~/zeroradius fetch --tags origin
mkdir -p /tmp/zr-deploy
git -C ~/zeroradius archive vX.Y.Z scripts/deploy | tar -x -C /tmp/zr-deploy
DEPLOY_ROOT=~/zeroradius bash /tmp/zr-deploy/scripts/deploy/deploy.sh --dry-run vX.Y.Z
```

After a deploy the checkout stays on the tag (detached `HEAD`); the next
release is applied the same way, not with `git pull`.

## 3. Primary: checks after the deploy

```bash
git log --oneline -1                                   # the new tag
docker ps --format '{{.Names}} {{.Status}}'
docker exec radius-backend python -m scripts.alembic current   # "(head)"
docker logs --since 10m radius-backend 2>&1 | grep -iE 'error|traceback'
ss -lun | grep -E ':(1812|1813|514) '                  # RADIUS and syslog listening
```

- Sign in to the panel. On the **Nodes** page the primary shows the new
  version and green.
- The dump path printed by the deploy exists (`ls -l ~/zr-deploy-backups`);
  keep it until the release has run for a while.
- The rollback images exist: `docker images | grep rollback-v<previous>`.

Then let the primary soak: the **Nodes** page offers replica updates only after
it has been green on the new version for `UPDATE_SOAK_MINUTES` (default 60).

## 4. Replica: checks before the order

On the replica:

```bash
cd ~/zeroradius
git status --short --untracked-files=no          # must print nothing
systemctl is-active zr-update-agent.timer        # active
journalctl -u zr-update-agent -n 20 --no-pager   # recent runs, no errors
ls -ld .update-agent                             # owned by the operator
docker inspect -f '{{range .Mounts}}{{.Destination}} {{end}}' radius-server \
  | grep -q /var/lib/zr-update && echo mounted   # the report reaches the heartbeat
docker exec radius-db sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mariadb -uroot -e "SHOW REPLICA STATUS\G"' \
  | grep -E 'Slave_(IO|SQL)_Running:|Seconds_Behind'
```

If the agent is not installed, or `mounted` is not printed, fix that first
([deployment.md](deployment.md) §6.5 "Replica update agent"), or update the
replica by hand.

## 5. Replica: authorize and follow the order

1. On the **Nodes** page, **Update to vX.Y.Z** on one replica, confirm with
   your password. If the button is missing, the page says why (soak not
   reached, release flagged, another update in progress, ...).
2. Follow it on the replica: `journalctl -u zr-update-agent -f`. Expected,
   within a few minutes: `RESULT: claimed order N (vX.Y.Z)`, then, once the
   primary has marked it running, the build, the health gate and
   `RESULT: updated to vX.Y.Z (was v<previous>)`.
3. On the **Nodes** page the replica goes `updating` → `updated`, shows the new
   version and stays green.

| You see | Meaning and what to do |
|---|---|
| `expired` | The claim never reached the primary. Check the mount and the agent's journal (step 4). |
| `failed`, quickly | The agent refused the order (`RESULT: refused order N: <reason>`: tag, SHA, dirty checkout). Nothing changed on the replica. |
| `rolled back` | The health gate failed; the previous release runs again. The journal names the check. |
| `failed` after a build | Build or rollback failed: check the replica by hand. A failed update blocks orders for other replicas until it is resolved. |

4. Next replica: one at a time, from step 4.

## 6. If something goes wrong

- **Primary rolled back.** Nothing else to do on the nodes; read the failed
  check in the log, fix, release again.
- **Go back after a successful deploy.** [ha-guide.md](ha-guide.md) "Roll
  back": rollback images and the previous checkout; the database dump only
  when the downgrade is not enough (it discards writes since the dump and
  replicates to every replica).
- **Replica in a bad state.** Update it by hand
  ([ha-guide.md](ha-guide.md) "Manual replica update") or retag its
  `rollback-v<previous>` images and check out the previous tag.
