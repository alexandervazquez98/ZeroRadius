# Automation engine

> **Status:** pending (#274). Sections are filled in as each issue is delivered.

Ansible run by ZeroRadius through `ansible-runner`, with the vendor collections. No AWX: permissions, approvals and audit stay in ZeroRadius.

## 1. Architecture

_Pending (#274)._ ansible-runner, execution environment, inventory built from the NAS.

## 2. Collections and custom modules

_Pending (#274)._ `cisco.ios`, `cisco.nxos`, `arubanetworks.aoscx`, `community.routeros`; Moxa custom module.

## 3. Jobs

_Pending (#274)._ How a job is started, its states, logs and timeouts.

## 4. Security

_Pending (#274)._ How credentials reach a job without being written to disk or logs.

## 5. High availability

_Pending (#274)._ Runs only on the primary; what happens to a job during failover.

---

Back to the [NetDevOps guide](README.md).
