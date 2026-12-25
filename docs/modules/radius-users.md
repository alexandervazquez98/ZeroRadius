# Module — RADIUS user passwords

How ZeroRadius stores, resets and hands over RADIUS user passwords
(`radcheck` password rows). Admin panel accounts are a different module:
see [`admin-users.md`](admin-users.md).

## 1. Write-only passwords

- The API never returns a password value: password rows come back with
  `value: null` and `has_password: true` (#101 A). The Users page shows
  "(password set)".
- Audit entries for password rows store `"value": "***"`.
- Settable types: `Cleartext-Password`, `MD5-Password`, `NT-Password`.
  Which NAS each type works with is in
  [`docs/01-nas-provisioning.md`](../01-nas-provisioning.md#3-vendor-notes).

## 2. Admin reset (#101 B)

Users → key button on a password row → **Reset password**:

- **Set password**: type it once (never echoed back).
- **Generate password**: the server creates one and shows it **once**.

API: `POST /users/check/{id}/reset-password`. Audited as `PASSWORD_RESET`
without the value. A reset revokes any pending setup link.

## 3. Self-service setup link (#101 C)

For users who should choose their own password, so the operator never
knows it.

1. Users → key button → choose the password type → **Generate setup link**.
2. The modal shows the URL `https://<zeroradius>/setup-password/<token>`
   **once**. Copy it and send it to the user by email yourself; ZeroRadius
   does not send email.
3. **The user's current password is blocked immediately.** The user
   cannot authenticate on any NAS until they open the link and set a new
   password.
4. The user opens the link (no login), enters the password twice, and it
   is stored with the type chosen in step 1.

Rules:

| Rule | Behavior |
|---|---|
| Lifetime | 72 hours from generation |
| Use | Once. A second attempt gets "already used" |
| New link for the same user | Replaces the previous one ("replaced or cancelled") |
| Admin reset while pending | Cancels the link |
| Link expires unused | The user stays blocked; generate a new link or reset the password |
| Storage | Only the SHA-256 of the token is stored (`password_setup_links`) |

The Users table shows the latest link of each password row:

- **Setup link pending · by `<admin>` · valid until `<date>`**: the URL still works.
- **Setup link expired `<date>` · by `<admin>`**: the URL no longer works.
- **Set via link `<date>` · by `<admin>`**: the user already set the password.

### Email template (Spanish)

ZeroRadius does not send the link. Copy the URL from the modal into an
email like this one, replacing the `<...>` placeholders:

```text
Asunto: Configura tu contraseña de acceso a la red

Hola <nombre>:

Se generó un enlace para que configures tu contraseña de acceso a los
equipos de red con el usuario <usuario>.

Enlace: <URL copiada de ZeroRadius>

- El enlace es personal y funciona una sola vez.
- Vence el <fecha y hora de "valid until">. Si vence sin usarse, pide uno nuevo.
- Tu contraseña anterior ya no funciona: podrás acceder de nuevo cuando
  configures la nueva desde el enlace.
- Nadie del equipo de soporte conocerá tu contraseña ni te la pedirá.

Si no solicitaste este cambio, avísanos respondiendo a este correo.

Saludos,
<equipo / firma>
```

Audit: `PASSWORD_SETUP_LINK_CREATED` (admin, type, expiry) and
`PASSWORD_SETUP_LINK_USED` (user, type, who created the link). Neither
records the token or the password.

API: `POST /users/check/{id}/setup-link` (admin/superadmin), public
`GET`/`POST /password-setup/{token}`. See
[`docs/api-reference.md`](../api-reference.md).

## 4. AI assistants (#395)

A RADIUS user that an AI assistant uses to check devices can be marked, so its
logins do not push those of people off the first pages of System Audit.

**Users → Edit** the password row → **Mark as AI assistant** (admin or
superadmin). The mark applies at once, asks first and is audited. The same
button removes it.

| Where | What changes |
|---|---|
| Users | An **AI assistant** badge |
| System Audit | Its logins, accepted and rejected, are in the **AI Assistants** tab and not in **RADIUS Access** |
| Configuration history, Change Control | New changes show **AI assistant: `<account>`** and can be filtered ([rules](../netdevops/change-control.md#who-made-a-change)) |

- **It gives no permission.** What the account can do still comes from its
  access policies. To limit it (read only, one set of devices), use those.
- The mark is the RADIUS group `zr-ai-assistants`, stored with the lowest
  precedence. The group takes no attributes and cannot be used by an access
  policy, a bandwidth profile or as the new name of a macro.
- A user cannot be a service account and an AI assistant at once (`409`). If
  both memberships are written to the database by hand, it counts as a service
  account.
- The tab uses the current members: marking or unmarking also moves past
  logins. The author stored with a past configuration change stays.
- Renaming the user keeps the mark; deleting its last password removes it.
- Only the view changes: every login is recorded as before, and alerts and
  notifications are the same.

## 5. Cross-references

- [`docs/api-reference.md`](../api-reference.md)
- [`docs/modules/audit.md`](audit.md)
- [`docs/01-nas-provisioning.md`](../01-nas-provisioning.md)
