#!/bin/sh
# Render alertmanager.yml from the environment, then exec Alertmanager.
set -eu
esc() { printf '%s' "$1" | sed -e 's/[\\|&"]/\\&/g'; }
case "${SMTP_REQUIRE_TLS:-true}" in true|false) ;; *) echo "SMTP_REQUIRE_TLS must be true or false" >&2; exit 1 ;; esac
umask 077
printf '%s' "${SMTP_AUTH_PASSWORD:-}" > /tmp/smtp_auth_password
sed \
  -e "s|\${SMTP_SMARTHOST}|$(esc "$SMTP_SMARTHOST")|g" \
  -e "s|\${SMTP_FROM}|$(esc "$SMTP_FROM")|g" \
  -e "s|\${SMTP_TO}|$(esc "$SMTP_TO")|g" \
  -e "s|\${SMTP_AUTH_USERNAME}|$(esc "${SMTP_AUTH_USERNAME:-}")|g" \
  -e "s|\${SMTP_REQUIRE_TLS}|${SMTP_REQUIRE_TLS:-true}|g" \
  /etc/alertmanager/alertmanager.tmpl.yml > /tmp/alertmanager.yml
exec /bin/alertmanager --config.file=/tmp/alertmanager.yml --storage.path=/alertmanager
