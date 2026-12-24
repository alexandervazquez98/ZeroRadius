---
goal: Document the Dictionary Management module so an AI agent can CRUD RADIUS vendor/custom dictionary files, upload them, and fetch attributes/enums.
audience: agent + human
prerequisites:
  - None; ZeroRadius ships the Cisco, MikroTik and Cambium dictionaries
  - The `radius-server` container running (for built-in dictionaries)
inputs:
  - JWT
outputs:
  - Rows in `radius_dictionaries`, replicated to every node
  - Every RADIUS node restarted with the new set, if it loads
---

# Module — Dictionaries

> **Scope:** `/dictionary/*` (router) + `frontend/src/pages/Dictionaries.jsx`
> + `backend/app/services/dictionary_loader.py` +
> `backend/app/services/dictionary_store.py` + `radius/dictionaries.pl`.

## 1. Purpose

Manage **custom** RADIUS dictionaries (vendor-specific ATTRIBUTE / VALUE
declarations). Combined with the FreeRADIUS built-in dictionaries, the
attribute selector in the Groups UI consumes them.

The module also exposes **read-only** access to the FreeRADIUS built-in
dictionaries (`/dictionary/builtin/*`) and to recent FreeRADIUS log lines
(`/dictionary/radius-logs`).

### How a change reaches every node (#378)

| Piece | What it holds |
|---|---|
| `backend/dictionaries/` | The files of the release (tracked in Git; the panel never changes them) and a copy of the uploaded ones, only for a rollback to v1.25.0 or older |
| Table `radius_dictionaries` | What the panel uploaded, edited, renamed or deleted. A row wins over the file with the same name; a row without content removes it |
| `backend/dictionaries_active/` | The resulting set, rebuilt by the backend; the panel reads from it |
| Volume `radius_dictionaries` | The set in use by the RADIUS of the node, the last one that worked |

1. The panel stores the change and restarts the RADIUS of the primary.
2. Replication carries the row to every replica.
3. `radius/dictionaries.pl` runs in every `radius-server`. It compares the set of
   its **local** database with the one in use every `DICT_SYNC_INTERVAL` seconds.
4. When it is different, the replicas take turns by name: the first one waits
   `DICT_REPLICA_DELAY` seconds, the second one twice as long, and so on. The nodes
   do not restart together.
5. It checks that FreeRADIUS loads the new set and then restarts `radius-server`.
   **A set that does not load restarts nothing:** the node keeps the previous one,
   writes the cause in the `radius-server` log and turns yellow on the Nodes page.

A replica that was offline applies the change when it returns, and a new or
promoted replica builds the same set. With the default settings the first replica
has the change in about two minutes, and each of the others one minute later.

The restart of a node takes a few seconds; its devices use their other RADIUS
server meanwhile.

## 2. URL surface

Base path: `/dictionary`

| Method | Path | Roles | Notes |
|---|---|---|---|
| `GET` | `/files` | any active user | List custom dictionary filenames |
| `POST` | `/upload` | `admin` / `superadmin` | Upload (multipart/form-data); auto-converts v4 types; restarts radius |
| `POST` | `/rename?old_name=…&new_name=…` | `admin` / `superadmin` | Rename + restart radius |
| `DELETE` | `/{filename}` | `admin` / `superadmin` | Delete + restart radius |
| `GET` | `/content/{filename}` | any active user | Read raw content |
| `PUT` | `/content/{filename}` | `admin` / `superadmin` | Overwrite content + restart radius |
| `GET` | `/builtin` | any active user | List built-in dictionary files (skipping Motorola — replaced by custom Cambium) |
| `GET` | `/builtin/{filename}` | any active user | Read built-in content (filename pattern-enforced) |
| `GET` | `/attributes` | any active user | Merged custom + built-in attribute list |
| `GET` | `/values/{attribute_name}` | any active user | Enum values for a given attribute |
| `GET` | `/radius-logs?lines=N` | `admin` / `superadmin` | Filtered FreeRADIUS logs for diagnosis |

Writes restart RADIUS, so they need the same roles as NAS management. The
UI hides upload, rename, delete, save and the log panel for other roles; they
can still open a dictionary read-only.

## 3. Custom dictionary CRUD

### 3.1 Upload

```bash
TOKEN=$(curl -sS -X POST http://localhost:8000/auth/token \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "username=admin&password=BootStrap\!2026" | jq -r '.access_token')

curl -sS -X POST http://localhost:8000/dictionary/upload \
  -H "Authorization: Bearer $TOKEN" \
  -F "file=@./cambium_supplement.dict" | jq .
```

**Expected output:**

```json
{
  "message": "Dictionary cambium_supplement.dict uploaded successfully. 2 FreeRADIUS 4.x type(s) were auto-converted to 3.x equivalents."
}
```

**Failure:**

```json
{ "detail": "File too large. Maximum size is 1MB." }   // size cap
{ "detail": "Path '...' contains invalid characters" } // validation
{ "detail": "Vendor ID conflict detected — FreeRADIUS would fail to start: Vendor ID 311 (Microsoft) conflicts with built-in FreeRADIUS vendor 'Microsoft'..." } // vendor collision
```

After every upload / rename / delete / content-update, the `radius-server`
container of the primary is restarted (FreeRADIUS only loads dictionaries at
startup). The other nodes follow by themselves (section 1).

#### 3.1.1 Vendor-ID collision check (issue #76)

The upload validator rejects dictionaries whose `VENDOR` line uses a vendor
ID that the running `radius-server` container is *actually* already
loading.  The check is **dynamic** — it asks the live container for the
set of vendor dictionaries present in `/usr/share/freeradius/` (cached
for the process lifetime) and rejects only collisions with that set.

> **What changed:** historically the validator used a hard-coded list
> of ~15 vendor IDs (Cisco 9, 3Com 43, Ascend 529, …) that
> approximated the *upstream* FreeRADIUS image.  But the
> [`radius/Dockerfile`](../../radius/Dockerfile) deliberately removes
> most vendor dictionaries from the image, so the historical list was
> wrong: a user trying to upload `dictionary.cisco` (vendor 9) was
> rejected even though Cisco was not present in the container.
>
> After the fix the fallback list mirrors the *post-Dockerfile* reality
> — only Microsoft (311) is actually shipped — so vendor IDs that the
> Dockerfile stripped (Cisco 9, Mikrotik 14988, Ruckus 25053, …) are
> now accepted.

**Without the panel: drop-in path** — if the panel cannot be used, copy the file
into the directory of the primary and restart the backend, which stores it in the
database:

```bash
sudo cp dictionary.acme /abs/path/to/repo/backend/dictionaries/
docker compose restart backend
```

Only a name that the panel has never had is stored: for an existing one, edit it
in the panel. A file copied only on a replica makes that node differ from the
primary, and the Nodes page shows it.

**Shipped out of the box:** `backend/dictionaries/dictionary.cisco`
ships in the repository so `shell:priv-lvl=15` (Cisco-AVPair) replies
work immediately after a fresh `docker compose up -d` — no upload
required.  The file declares the minimal `VENDOR Cisco 9` /
`BEGIN-VENDOR Cisco` / `ATTRIBUTE Cisco-AVPair 1 string` /
`END-VENDOR Cisco` block; replace it via the upload endpoint or
the drop-in path above if you need the full official Cisco
dictionary.

`backend/dictionaries/dictionary.mikrotik` (vendor 14988) also ships by
default (#99). It is the unmodified upstream file from
`freeradius/freeradius-server:3.2.3` and defines `Mikrotik-Group`, the
attribute RouterOS uses to pick the login group (`full` / `write` /
`read`). Without it FreeRADIUS cannot send `Mikrotik-Group` and the router
falls back to `/user aaa default-group`. See
[`docs/01-nas-provisioning.md`](../01-nas-provisioning.md#3-vendor-notes).

### 3.2 Content

The content endpoints return and accept the raw `*.dict` file as a string.
Pydantic validates: filename pattern, no `..`, no absolute paths.

## 4. Built-in dictionaries

Read-only introspection of FreeRADIUS built-in vendor dictionaries
(`/usr/share/freeradius/dictionary.*`):

- `/builtin` returns `[{filename, vendor}]` for each `dictionary.<vendor>`,
  except `dictionary` (the global index) and `dictionary.motorola*`
  (disabled by the Dockerfile in favour of custom Cambium).
- `/builtin/{filename}` is path-traversal-safe via a regex check
  (`dictionary\.[a-zA-Z0-9._-]+`).

## 5. Attribute & value queries

- `/attributes` returns the merged catalogue (custom > built-in precedence;
  built-ins tagged with a `[Sistema] dictionary.*` prefix in the `dictionary`
  field for UI grouping).
- `/values/{attribute_name}` returns `[{name, value}]` enums for selectors.

## 6. Failure modes

| Symptom | Cause | Fix |
|---|---|---|
| `503 "Could not read built-in dictionaries from radius-server"` | `radius-server` container is down | `docker compose up -d radius` |
| `413 "File too large"` | Upload > 1 MB | Split or compress |
| `400 "Invalid built-in dictionary filename"` | Filename outside `dictionary\.[a-zA-Z0-9._-]+` | Use built-in naming |
| Nodes page: `the current dictionaries do not load` | FreeRADIUS rejects the set; the node still uses the previous one | `docker logs radius-server 2>&1 \| grep dictionaries:` shows the cause; fix or delete the dictionary in the panel |
| Nodes page: `dictionaries differ from the primary` | The change has not reached the replica, or it has a file of its own in `backend/dictionaries/` | Check the replication; remove the extra file and restart its `radius-server` |
| A group replies with an attribute that no dictionary defines | FreeRADIUS answers **Access-Reject** and the log does not say why | Upload the dictionary before you use the attribute |
| After upload the radius-server keeps using the old attribute | Restart may have failed | `docker compose logs radius`; `/dictionary/radius-logs?lines=200` for diagnosis |

## 7. Cross-references

- **Architecture / docker socket mount (used for restart):** [`docs/architecture.md`](../architecture.md#3-process-level-integration)
- **RADIUS log viewer:** [`docs/04-live-log-viewer.md`](../04-live-log-viewer.md)
- **Groups UI (consumer of /attributes + /values):** [`docs/modules/groups.md` *](https://github.com/alexandervazquez98/ZeroRadius/blob/main/frontend/src/pages/Groups.jsx) *(module doc not yet written; see JSDoc in the file)*
