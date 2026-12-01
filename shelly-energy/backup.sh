#!/usr/bin/env bash
# Backup everything that cannot be recreated from this repository:
#   - data/state.json            (exporter ledger: usage + cost per day)
#   - .env                       (your prices, passwords)  -> keep the archive private!
#   - prometheus + grafana volumes (graph history, Grafana settings)
# Usage: ./backup.sh [target-dir]      (default: ./backups)
set -euo pipefail
umask 077   # archives contain .env (passwords): never readable by other users
cd "$(dirname "$0")"
OUT="${1:-./backups}"; mkdir -p "$OUT"
TS=$(date +%Y%m%d-%H%M%S)
PROJ=$(basename "$PWD" | tr 'A-Z' 'a-z' | tr -cd 'a-z0-9_-')
tar czf "$OUT/ledger-$TS.tgz" data/state.json .env
for v in prometheus-data grafana-data; do
  docker run --rm -v "${PROJ}_${v}:/v:ro" -v "$(cd "$OUT" && pwd):/out" alpine \
    tar czf "/out/${v}-$TS.tgz" -C /v .
done
chmod 600 "$OUT"/*-"$TS".tgz
echo "Backup written to $OUT (ledger-, prometheus-data-, grafana-data- *$TS.tgz)"
echo "Copy these files off the server (NAS, cloud, other PC)."
