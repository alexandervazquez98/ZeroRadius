# Automation engine

> **Status:** documented (#274). Credential rotation (#270, #271) and standard changes (#275–#278) build on it.

Ansible run by ZeroRadius through `ansible-runner`, with the vendor collections. No AWX: permissions, approvals and audit stay in ZeroRadius.

## 1. Architecture

```
Panel / API ──► backend (primary) ──► automation_runs (pending)
                    │
                    │  worker of the credential_rotation module
                    ▼
   POST http://ansible:8890/runs  (token + caller must be the backend)
                    │
                    ▼
   radius-ansible: ansible-runner in /run/zr-ansible/<run> (tmpfs)
                    │  SSH to the devices
                    ▼
   result per host ──► backend ──► automation_runs (final state)
```

- The engine belongs to the **Credential rotation** module. Enabling the module starts the engine; it does not rotate anything by itself.
- The runner is the `ansible` compose service (container `radius-ansible`, image `zeroradius-ansible`, compose profile `netdevops`). It has no published port: only the backend reaches it, on the internal network.
- The inventory is built for each run from **Device Access → NAS**: management IP and port, Oxidized model as the platform, and the NAS credential profile. Nothing is kept in the runner between runs.

### Enabling the engine

Requirements: the **Device access** module with credential profiles ([credential-vault.md](credential-vault.md)).

1. Add to the primary's `.env`:

   ```ini
   # Shared secret between the backend and the runner (letters and digits).
   ANSIBLE_API_TOKEN=<openssl rand -hex 32>
   # Start the Oxidized and Ansible containers with the stack.
   COMPOSE_PROFILES=netdevops
   ```

   If `COMPOSE_PROFILES` already lists profiles, add `netdevops` to the list.

2. Build the runner image and recreate the stack:

   ```bash
   docker compose build ansible
   docker compose up -d
   ```

3. On **Modules**, enable **Credential rotation**. It is refused with
   `ANSIBLE_API_TOKEN is not set` or `The automation engine is not installed: start the stack with the netdevops profile`
   until steps 1–2 are done.
   Later releases update the runner with the rest of the stack: `scripts/deploy/deploy.sh` builds and rolls back its image whenever the `radius-ansible` container exists.
4. Within a minute `radius-ansible` is running and healthy. Open **Automation** and run the test playbook on one NAS.

## 2. Collections and custom modules

Pinned in the runner image (`ansible/requirements.txt`, `ansible/requirements.yml`). A new version only arrives with a ZeroRadius release.

| Vendor | NAS model (Device Access) | Ansible |
|---|---|---|
| Cisco IOS / IOS-XE | `ios` | `cisco.ios` over `network_cli` |
| Cisco NX-OS | `nxos` | `cisco.nxos` over `network_cli` |
| ArubaOS-CX | `aoscx` | `arubanetworks.aoscx` over `network_cli` |
| MikroTik RouterOS | `routeros` | `community.routeros` over `network_cli` |
| Moxa managed switches | `moxa` | `zr.moxa` (shipped with ZeroRadius) |

A NAS with any other model is recorded as **skipped: unsupported platform** and is not sent to the runner. The **Automation** column of **Device Access → NAS management** shows these NAS as *Unsupported model*, and the form, the bulk assignment and the CSV import warn about them. Upper and lower case make no difference. An enable secret in the credential profile is used for privilege escalation (`become` with `enable`).

### Moxa (`zr.moxa`)

No Ansible collection covers Moxa, so ZeroRadius ships `zr.moxa` (`ansible/collections/ansible_collections/zr/moxa/`), built on Netmiko's `moxa_nos` driver with the prompt handling verified for config backup (ANSI cursor moves before the `MOXA_<hostname>#` prompt).

| Module | Does |
|---|---|
| `zr.moxa.moxa_command` | Runs `show` commands only and returns their output. |
| `zr.moxa.moxa_config` | Enters `configure`, sends the lines, `end`, and runs `save config` only with `save: true`. Stops at the first rejected line and never saves after an error. `show_after` runs `show` commands in the same session, for changes that make the next login fail; the result says how many lines were `applied`. In check mode it connects to nothing. |

Verified on EDS-G516E firmware V6.7 over SSH: `show version`, and setting then removing a port name (`interface ethernet 1/5`, `name ...`, `no name`) without saving. The switch accepts one SSH session at a time and refuses new sessions for 15–30 s after a failed login.

## 3. Jobs

Only the built-in playbooks can run. In this release:

| Playbook | Effect |
|---|---|
| `zr_show_version` | Read only: `show version` (`/system resource print` on RouterOS) on each target; the first lines become the host result. |

- **Start:** a superadmin opens **Automation**, selects NAS and runs the playbook (`POST /automation/runs` with `playbook`, `nas_ids`, `purpose`). The request is audited as `automation_run_request`.
- **Choosing devices:** filter by category or text and use **Select all shown**. The selection is kept when the filters change; the form says how many selected devices the filters hide. A run takes at most 100 devices.
- **Finding a run:** the list names the devices of each run. The search box matches device name or address, playbook, purpose, requester and state; `#7` opens the list on run 7.
- **States:** `pending` → `running` → `successful`, `failed`, `timeout` or `error`. A run left `running` by a backend restart ends as `error` (*Interrupted by a restart of the backend*).
- **One at a time:** the worker takes the oldest pending run; the runner refuses a second concurrent run.
- **Timeout:** 600 s per run.
- **Record:** who, purpose, playbook, target NAS, timestamps, per-host result (`ok`, `changed`, `failed`, `unreachable`, `skipped` with a message) and the Ansible output with secrets masked (cut to 64 KiB). Admins, superadmins and auditors can read the records (`GET /automation/runs`, `GET /automation/runs/{id}`).

## 4. Security

Credentials are decrypted by the backend only when a run starts and travel only in the body of the internal request to the runner.

- **Password from a RADIUS user:** read when the run starts (see [credential vault](credential-vault.md#password-from-a-radius-user)). If the user cannot be used, the device is skipped with the reason.
- **SSH host keys:** the backend sends the stored key of each host. The runner checks it inside every paramiko connection (network_cli and Netmiko), before authentication, and reports the offered key back; see [SSH host keys](credential-vault.md#4-ssh-host-keys). A runner image older than the backend is refused (`rebuild its image`).
- **Access to the runner:** header `X-ZR-Ansible-Token` (constant-time comparison) **and** the caller must be the backend container. `GET /health` is the only route without the token and returns no data.
- **In the runner:** the inventory with the passwords is written only to `/run/zr-ansible/<run>`, a tmpfs (RAM) directory with mode 0700, and is deleted when the run ends, also after an error or a timeout. Leftovers are wiped when the runner starts. The root filesystem is read-only.
- **Never stored:** passwords are not on any command line, not in the container environment (`docker inspect`), not in logs, not in the run record and not in the audit log. No Ansible log file, fact cache or retry file is written.
- **Masking:** every password and enable secret of the run, also URL-encoded or JSON-escaped, is replaced with `********` in the output and in each host message, first in the runner and again in the backend.
- **Audit:** each run writes one `credential_read` entry (purpose and number of NAS), never the secrets.

## 5. High availability

- Runs execute only on the primary. On a replica, starting a run is refused with `409 Automation runs only on the primary node` and nothing is recorded. The replica compose override keeps the runner behind the `primary-only` profile.
- The run records replicate with the database, so the history is visible on every node.
- After a promotion, set `ANSIBLE_API_TOKEN` and the `netdevops` profile on the new primary, build the runner image and recreate the stack. A run that was `running` on the old primary stays in that state until the new primary's backend starts and marks it `error`.

---

Back to the [NetDevOps guide](README.md).
