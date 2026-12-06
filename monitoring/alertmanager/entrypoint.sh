#!/bin/sh
# Render alertmanager.yml from the environment, then exec Alertmanager.
# The SMTP password goes to a file (smtp_auth_password_file), never into the
# rendered config. ZR_AM_* override paths and skip the exec (tests).
set -eu

TEMPLATE="${ZR_AM_TEMPLATE:-/etc/alertmanager/alertmanager.tmpl.yml}"
OUTPUT="${ZR_AM_OUTPUT:-/tmp/alertmanager.yml}"
PASSWORD_FILE="${ZR_AM_PASSWORD_FILE:-/tmp/smtp_auth_password}"

# Values are placed inside double-quoted YAML strings: escape them for YAML
# (backslash, double quote), then for the sed replacement (backslash, &, |).
esc() {
    printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' | sed -e 's/[\\|&]/\\&/g'
}

nl='
'
value=""
for name in SMTP_SMARTHOST SMTP_FROM SMTP_TO SMTP_AUTH_USERNAME; do
    eval "value=\${$name:-}"
    case "$value" in
        *"$nl"*) echo "$name must be a single line" >&2; exit 1 ;;
    esac
done
case "${SMTP_REQUIRE_TLS:-true}" in
    true|false) ;;
    *) echo "SMTP_REQUIRE_TLS must be true or false" >&2; exit 1 ;;
esac

umask 077
printf '%s' "${SMTP_AUTH_PASSWORD:-}" > "$PASSWORD_FILE"
sed \
  -e "s|\${SMTP_SMARTHOST}|$(esc "$SMTP_SMARTHOST")|g" \
  -e "s|\${SMTP_FROM}|$(esc "$SMTP_FROM")|g" \
  -e "s|\${SMTP_TO}|$(esc "$SMTP_TO")|g" \
  -e "s|\${SMTP_AUTH_USERNAME}|$(esc "${SMTP_AUTH_USERNAME:-}")|g" \
  -e "s|\${SMTP_REQUIRE_TLS}|${SMTP_REQUIRE_TLS:-true}|g" \
  "$TEMPLATE" > "$OUTPUT"

[ -n "${ZR_AM_RENDER_ONLY:-}" ] && exit 0
exec /bin/alertmanager --config.file="$OUTPUT" --storage.path=/alertmanager
