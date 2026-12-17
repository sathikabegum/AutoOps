#!/usr/bin/env bash
# Start Prometheus and Grafana for the Nexus lab, in the foreground. Ctrl+C stops both.
# Everything listens on 127.0.0.1 only, uses unusual ports, and keeps its data inside
# autoops_ai/observability/.state. Nothing is installed as a background service.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/observability"
state="$here/.state"
prom_port="${NEXUS_PROMETHEUS_PORT:-9091}"
grafana_port="${NEXUS_GRAFANA_PORT:-3100}"

command -v prometheus >/dev/null || { echo "Install Prometheus first: brew install prometheus" >&2; exit 1; }
command -v grafana >/dev/null || { echo "Install Grafana first: brew install grafana" >&2; exit 1; }
grafana_home="${NEXUS_GRAFANA_HOME:-$(brew --prefix grafana 2>/dev/null)/share/grafana}"
[[ -d "$grafana_home" ]] || { echo "Grafana home not found: $grafana_home (set NEXUS_GRAFANA_HOME)" >&2; exit 1; }
mkdir -p "$state/prometheus" "$state/grafana/data" "$state/grafana/logs" "$state/grafana/plugins"

prometheus --config.file="$here/prometheus.yml" --storage.tsdb.path="$state/prometheus" \
  --web.listen-address="127.0.0.1:$prom_port" --log.level=warn &
prom_pid=$!

export NEXUS_GRAFANA_DASHBOARDS="$here/grafana/dashboards"
export GF_PATHS_DATA="$state/grafana/data" GF_PATHS_LOGS="$state/grafana/logs" GF_PATHS_PLUGINS="$state/grafana/plugins"
export GF_PATHS_PROVISIONING="$here/grafana/provisioning"
export GF_SERVER_HTTP_ADDR=127.0.0.1 GF_SERVER_HTTP_PORT="$grafana_port"
export GF_AUTH_ANONYMOUS_ENABLED=true GF_AUTH_ANONYMOUS_ORG_ROLE=Viewer
export GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH="$NEXUS_GRAFANA_DASHBOARDS/nexus.json"
export GF_ANALYTICS_REPORTING_ENABLED=false GF_ANALYTICS_CHECK_FOR_UPDATES=false GF_NEWS_NEWS_FEED_ENABLED=false
if [[ "$prom_port" != 9091 ]]; then
  echo "Note: the Grafana data source expects Prometheus on 9091; edit grafana/provisioning/datasources/prometheus.yml" >&2
fi
grafana server --homepath "$grafana_home" >"$state/grafana/logs/console.log" 2>&1 &
grafana_pid=$!

cleanup() { kill "$grafana_pid" "$prom_pid" 2>/dev/null || true; wait 2>/dev/null || true; }
trap cleanup EXIT
trap 'exit 130' INT TERM
echo "Prometheus  http://127.0.0.1:$prom_port   (targets: http://127.0.0.1:$prom_port/targets)"
echo "Grafana     http://127.0.0.1:$grafana_port   (opens on the AutoOps Nexus dashboard; Ctrl+C stops both)"
while kill -0 "$prom_pid" 2>/dev/null && kill -0 "$grafana_pid" 2>/dev/null; do sleep 1; done
echo "Prometheus or Grafana stopped. Grafana log: $state/grafana/logs/console.log" >&2
exit 1
