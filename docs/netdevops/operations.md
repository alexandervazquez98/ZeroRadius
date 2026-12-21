# Operating the NetDevOps modules

> **Status:** in progress. Each section grows as modules are delivered.

## 1. Enabling and disabling modules

See [modules.md](modules.md). Every module is off after an upgrade.

## 2. High availability

Module data lives in the database and replicates to every node. Module
background jobs, Oxidized and the automation engine run only on the primary.
The vault key `ZR_VAULT_KEY` does not replicate: copy it to every replica that
may be promoted ([credential-vault.md](credential-vault.md#5-high-availability)).
_Failover behaviour per module: pending (#266, #274)._

## 3. Upgrades

_Pending: upgrade notes per release are in the [CHANGELOG](../../CHANGELOG.md)._

## 4. Backup and restore

- **Vault key:** back up `ZR_VAULT_KEY` apart from the database backups;
  without it stored credentials are lost ([credential-vault.md](credential-vault.md#2-encryption-key)).
- _Configuration Git repository: pending (#266)._

## 5. Troubleshooting

_Pending: one entry per module as it is delivered._

---

Back to the [NetDevOps guide](README.md).
