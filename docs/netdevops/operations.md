# Operating the NetDevOps modules

> **Status:** in progress. Each section grows as modules are delivered.

## 1. Enabling and disabling modules

See [modules.md](modules.md). Every module is off after an upgrade.

## 2. High availability

Module data lives in the database and replicates to every node. Module
background jobs, Oxidized and the automation engine run only on the primary.
_Failover behaviour per module: pending (#266, #274)._

## 3. Upgrades

_Pending: upgrade notes per release are in the [CHANGELOG](../../CHANGELOG.md)._

## 4. Backup and restore

_Pending (#265, #266): encryption key and the configuration Git repository._

## 5. Troubleshooting

_Pending: one entry per module as it is delivered._

---

Back to the [NetDevOps guide](README.md).
