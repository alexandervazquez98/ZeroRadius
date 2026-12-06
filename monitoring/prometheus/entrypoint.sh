#!/bin/sh
# Render the Prometheus config (only the panel TLS switch is templated), then exec Prometheus.
set -eu
case "${PANEL_TLS_INSECURE_SKIP_VERIFY:-true}" in
  true|false) skip="${PANEL_TLS_INSECURE_SKIP_VERIFY:-true}" ;;
  *) echo "PANEL_TLS_INSECURE_SKIP_VERIFY must be true or false" >&2; exit 1 ;;
esac
sed "s|\${PANEL_TLS_INSECURE_SKIP_VERIFY}|$skip|g" /etc/prometheus/prometheus.tmpl.yml > /tmp/prometheus.yml
exec /bin/prometheus \
  --config.file=/tmp/prometheus.yml \
  --storage.tsdb.path=/prometheus \
  --storage.tsdb.retention.time="${PROMETHEUS_RETENTION:-30d}"
