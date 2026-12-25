# Operating the NetDevOps modules

> **Status:** in progress. Each section grows as modules are delivered.

## 1. Enabling and disabling modules

See [modules.md](modules.md). Every module is off after an upgrade.

## 2. High availability

Module data lives in the database and replicates to every node. Module
background jobs, Oxidized and the automation engine run only on the primary.
The vault key `ZR_VAULT_KEY` does not replicate: copy it to every replica that
may be promoted ([credential-vault.md](credential-vault.md#6-high-availability)).
- **Config backup (#266):** Oxidized runs only on the primary (`primary-only` on replicas). After a promotion, add `netdevops` to the new primary's `COMPOSE_PROFILES` and recreate the stack; the Git history stays in the old primary's `oxidized_data` volume unless it was pushed to a remote.

- **Automation engine (#274):** the `radius-ansible` runner runs only on the primary (`primary-only` on replicas) and runs requested on a replica are refused. After a promotion, set `ANSIBLE_API_TOKEN` and the `netdevops` profile on the new primary, `docker compose build ansible` and recreate the stack ([automation-engine.md](automation-engine.md#5-high-availability)).

_Failover behaviour of later modules: pending (#270–#281)._

## 3. Upgrades

Upgrade notes per release are in the [CHANGELOG](../../CHANGELOG.md).

- **SSH host keys (#389):** rebuild the runner image and recreate the Oxidized
  container with the new `docker-compose.yml`. The first key of each device is
  stored at its next backup or run.

## 4. Backup and restore

- **Vault key:** back up `ZR_VAULT_KEY` apart from the database backups;
  without it stored credentials are lost ([credential-vault.md](credential-vault.md#2-encryption-key)).
- **Configuration Git repository (#266):** Docker volume `oxidized_data` (`repo/configs.git`). Back it up with the volume or push it to a remote with `OXIDIZED_GIT_REMOTE`; it is not in the database backup.

## 5. Troubleshooting

_Pending: one entry per module as it is delivered._

---

Back to the [NetDevOps guide](README.md).
