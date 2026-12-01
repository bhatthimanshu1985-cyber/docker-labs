# Step-by-step: build the whole system from scratch (disaster recovery)

Use this when the server is gone, or for a first install. Total time ≈ 30 min plus ≈ 10 min for the
history import. You need: a Linux machine with Docker, the Shelly's IP, your electricity contract
(prices) and access to PRTG.

## 0. Collect the facts you need

| Item | Where | Example (original setup) |
|---|---|---|
| Shelly Pro 3EM IP | router / Shelly app | `192.168.50.143` |
| Gross day price **HT**, ct/kWh | contract / Infra Fürth portal | `33.69` |
| Gross night price **NT**, ct/kWh | same | `23.81` |
| Gross base price, €/year | same ("Grundpreis brutto") | `182.77` |
| PRTG probe IP | PRTG | `192.168.50.249` |

## 1. Check the Shelly answers

```bash
curl -s http://<shelly-ip>/rpc/Shelly.GetDeviceInfo      # should print model SPEM-003CEBEU ("Pro3EM")
curl -s http://<shelly-ip>/rpc/Shelly.GetStatus | head -c 300
```
Gen2 RPC API, no authentication assumed (`"auth_en":false`). Give the Shelly a fixed IP / DHCP reservation.

## 2. Prepare the Linux server

```bash
sudo apt update && sudo apt install -y docker.io docker-compose-v2 git xxd
sudo systemctl enable --now docker
```
Make sure the server can reach the Shelly (`curl` above) and that the ports **9111** (exporter) and
**3000** (Grafana) are free. (9111 is used instead of 9101 because 9101 was taken on the original box;
change it in `docker-compose.yml` if you like.)

## 3. Get the code and configure

```bash
git clone <this repo> shelly-energy && cd shelly-energy
cp .env.example .env
nano .env
```
Set at least: `SHELLY_URL`, `PRICE_HT_CT`, `PRICE_NT_CT`, `BASE_FEE_EUR_YEAR`, `GRAFANA_ADMIN_PASSWORD`,
and (after step 5) `PRTG_PUSH_URL`.

## 4. Start the stack

```bash
docker compose up -d --build
docker compose ps                     # 3 containers "running"
docker compose logs --tail 20 exporter
curl -s localhost:9111/metrics | grep -E 'shelly_up|shelly_power_watts|shelly_price'
```
Expected: `shelly_up 1`, a power value, and `shelly_price_eur_per_kwh` equal to your NT price at night /
HT price by day. Prometheus target check: the `shelly-energy` job is *up*.

## 5. PRTG sensor (usage + cost as sensor channels)

1. In PRTG open the device that should hold the sensor (any device on the probe; the original uses the
   device of the server running Docker) → **Add Sensor**.
2. Search **HTTP Push Data Advanced** (the *IoT* variant is not the right one). Set:
   * Sensor name: `Strom Shelly Pro 3EM`
   * TLS: HTTP, Port: `5050` (default), Request method: ANY
   * **Identification Token:** `shellyenergy`
   * No incoming data: ignore / switch to warning, as you prefer → **Create**.
3. **Firewall:** the PRTG *probe* machine must allow inbound **TCP 5050** from the Docker server
   (Windows: `New-NetFirewallRule -DisplayName "PRTG push 5050" -Direction Inbound -Protocol TCP -LocalPort 5050 -Action Allow`).
4. In `.env`: `PRTG_PUSH_URL=http://<probe-ip>:5050/shellyenergy`, then
   `docker compose up -d`.
5. Within ~60 s the sensor turns green and shows 18 channels. If not, see *Troubleshooting*.

Channels (PRTG identifies them **by name – don't rename**): Power total / L1 / L2 / L3, Tariff NT
active, Price now, Today HT / NT / energy / cost, Yesterday energy / cost, Month energy / cost, Last month
energy / cost, Year energy / cost. "cost" always includes the prorated base fee.

## 6. Grafana

Open `http://<server-ip>:3000`, log in as `admin` with `GRAFANA_ADMIN_PASSWORD`. The Prometheus datasource
and the dashboard **Strom / Shelly Pro 3EM** are provisioned automatically (tiles: power now, tariff now,
today/month kWh and cost; graphs: power, energy per hour/day HT/NT, cost per day, voltage).

## 7. Restore the history

Pick **A** if you have a backup, otherwise **B**.

### A. From a backup made with `./backup.sh`
```bash
docker compose down
tar xzf ledger-<ts>.tgz                          # restores data/state.json (and .env)
for v in prometheus-data grafana-data; do
  docker volume create shelly-energy_$v
  docker run --rm -v shelly-energy_$v:/v -v "$PWD:/b" alpine sh -c "cd /v && tar xzf /b/$v-<ts>.tgz"
done
docker compose up -d
```
(The volume prefix is the folder name of the project, `shelly-energy` if you cloned it as such.)

### B. From the Shelly's own memory (≈ 7 weeks of 1-minute data)
The Pro 3EM stores per-minute energy (`EMData.GetRecords`). The importer reads it, prices every
minute with the HT/NT schedule and your **current** prices, adds it to the ledger and creates Prometheus
blocks for the Grafana graphs. Older data than the Shelly keeps is gone unless you have a backup.

```bash
docker compose up -d && sleep 120      # let Prometheus take its first samples (they define the cut-off)
./tools/backfill.sh                    # ≈ 10 min, prints "ledger updated: +xxx kWh ..."
```
What it does (details in `tools/backfill.sh`): stops the exporter → `tools/backfill.py` reads
`/emdata/0/data.csv` in 2-day chunks → writes `data/hist.om` → `promtool` builds blocks → Prometheus is
stopped, its old data moved to `old/` inside the volume (not deleted), blocks copied into `data/` → stack
started. Run it **once**; the script refuses to run twice (`backfill_to` marker in `state.json`).

Gotchas learned the hard way:
* Prometheus stores its data in `/prometheus/data/` (not `/prometheus/`). Blocks copied one level too high
  are silently ignored.
* Counter series must be monotonic, or Prometheus `increase()` shows huge fake spikes. The importer keeps the
  cost series monotonic across the daylight-saving change.
* Old samples from before the import must not stay in the head block (they would create a jump); that is why
  step 4 of the script moves the old Prometheus data aside.

## 8. Backups (do this!)

```bash
./backup.sh /path/to/safe/place        # ledger + .env + Prometheus + Grafana volumes
```
Put it in a weekly cron job and copy the files off the server. The ledger (`data/state.json`) is the
only thing that cannot be rebuilt from this repo or from the Shelly (older than ≈ 7 weeks).

## Troubleshooting

| Symptom | Check |
|---|---|
| `shelly_up 0` | server cannot reach the Shelly; `docker compose logs exporter` shows the error; auth enabled on the Shelly? |
| PRTG sensor stays "no data" | log shows `Max retries exceeded` → probe firewall blocks 5050, wrong IP/token in `PRTG_PUSH_URL`; test `curl -X POST -d '{}' http://<probe>:5050/shellyenergy` |
| Cost looks wrong | prices in `.env` are *gross*; after a change run `docker compose up -d` (old days keep old price) |
| HT/NT kWh differ from the meter | switching times differ from `is_nt()` in `exporter/app.py` |
| Port 9101/9111/3000 already in use | change the left side of `ports:` in `docker-compose.yml` |
| Grafana graphs empty before today | history not imported yet → step 7 |
| Dashboard changes | edit `tools/gen_dash.py`, run it, `docker compose restart grafana` |
