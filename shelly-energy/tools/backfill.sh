#!/usr/bin/env bash
# One-off: import the Shelly's own 1-minute history into the ledger (state.json) and
# create Prometheus blocks so the Grafana graphs get the history too.
# Run from the repo root on the server:   ./tools/backfill.sh
# Takes ~10 min (the Shelly serves its CSV slowly). Run it ONCE on a fresh install.
set -euo pipefail
cd "$(dirname "$0")/.."
PROJ=$(basename "$PWD" | tr 'A-Z' 'a-z' | tr -cd 'a-z0-9_-')

echo "== 1/4 stopping exporter (it must not write state.json meanwhile)"
docker compose stop exporter

echo "== 2/4 reading Shelly history -> ledger + data/hist.om"
# cutoff = first sample Prometheus has; history before that is added to the ledger
docker compose run --rm --no-deps -v "$PWD/tools/backfill.py:/app/backfill.py" exporter python backfill.py

echo "== 3/4 creating Prometheus blocks"
mkdir -p data/blocks
docker run --rm --user "$(id -u):$(id -g)" --entrypoint promtool -v "$PWD/data:/work" prom/prometheus \
  tsdb create-blocks-from openmetrics /work/hist.om /work/blocks

echo "== 4/4 loading blocks into Prometheus (old data is moved aside, not deleted)"
docker compose stop prometheus
docker run --rm --user root --entrypoint sh \
  -v "${PROJ}_prometheus-data:/prometheus" -v "$PWD/data/blocks:/b" prom/prometheus -c '
    cd /prometheus && mkdir -p old && [ -d data ] && mv data "old/data-$(date +%s)"; mkdir -p data
    cp -r /b/* data/ && chown -R 65534:65534 data && ls data | wc -l'
docker compose up -d
echo "Done. Open Grafana, set the time range to 'Last 60 days'."
