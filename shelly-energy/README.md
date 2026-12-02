# Shelly Pro 3EM → usage + cost (HT/NT) → PRTG + Grafana

Reads a **Shelly Pro 3EM** over the local network, splits the energy into the **day (HT) / night (NT)**
tariff of **Infra Fürth**, calculates the cost in EUR (including the prorated base fee) and delivers it to

* **PRTG** (one "HTTP Push Data Advanced" sensor with 18 channels: power, today / yesterday / month /
  last month / year energy and cost, price now, tariff active)
* **Grafana** (Prometheus-backed dashboard "Strom / Shelly Pro 3EM", 5 years of history)

Everything runs in Docker on one Linux box (tested on Ubuntu with Docker Compose v2).

```
Shelly Pro 3EM ──HTTP RPC──► exporter ──/metrics──► Prometheus ──► Grafana
 (192.168.x.x)               (Python)   ──push JSON──► PRTG probe :5050
```

| Container | Job | Host port |
|---|---|---|
| `shelly-exporter` | polls the Shelly every 10 s, HT/NT split, cost ledger, PRTG push | 9111 |
| `shelly-prometheus` | stores history (5 years) | – |
| `shelly-grafana` | dashboard | 3000 |

## Quick start

```bash
git clone <this repo> shelly-energy && cd shelly-energy
cp .env.example .env && nano .env      # Shelly IP, prices, Grafana password, PRTG push URL
docker compose up -d --build
curl http://localhost:9111/prtg         # JSON that PRTG receives
```

Grafana: `http://<server-ip>:3000` (user `admin`, password = `GRAFANA_ADMIN_PASSWORD`).

**Rebuilding after losing the server? Follow [docs/SETUP.md](docs/SETUP.md)** – a complete step-by-step
guide from an empty machine to a working system, including PRTG and restoring the history
(from a backup or from the Shelly's own memory).

## Repository layout

| Path | Purpose |
|---|---|
| `exporter/app.py` | the exporter: tariff logic, ledger, Prometheus metrics, PRTG JSON/push |
| `exporter/extdata.py` | fetches and caches day-ahead prices, grid CO₂ and outdoor temperature |
| `docker-compose.yml`, `.env.example` | stack definition and settings template |
| `prometheus/`, `grafana/` | scrape config; provisioned datasource + dashboard JSON |
| `backup.sh` | backs up ledger, `.env`, Prometheus and Grafana volumes |
| `tools/backfill.sh`, `tools/backfill.py` | import the Shelly's own 1-minute history (≈7 weeks) |
| `tools/gen_dash.py` | regenerates `grafana/dashboards/energy.json` |
| `tools/test_logic.py` | tests for the tariff / cost logic (`python3 tools/test_logic.py`) |
| `docs/SETUP.md` | step-by-step install and disaster-recovery guide |

## Grafana dashboard

Sections: **Now** (power, tariff, price, today / yesterday / week / last week / month so far / cost since start, month and 12-month
forecast), **Live** (power, energy per clock hour HT/NT, per-phase power), **Daily** (last 31 days), **Weekly**
(last 13 ISO weeks), **Monthly & yearly** (bar charts plus tables with HT/NT kWh, cost split, base fee, average
€/kWh and NT share), **Grid** (voltage, current per phase).

Day / week / month / year figures come from the exporter's ledger (`shelly_calendar_energy_kwh`,
`shelly_calendar_cost_eur` with labels `bucket` = day|week|month|year and `label` = 2026-11-30 | 2026-W48 |
2026-11 | 2026), so they follow local midnight exactly and include the prorated base fee. How far back these
are published: `CALENDAR_DAYS` (62), `CALENDAR_WEEKS` (26), `CALENDAR_MONTHS` (24) in `.env`.
`shelly_forecast_cost_eur{period="month"}` = energy cost so far extrapolated to the end of the month + full monthly
base fee. `{period="year"}` is a 12-month projection: average daily energy cost since tracking started (`start_date`)
x 365 + a full year of base fee (it is not limited to the calendar year). The PRTG channels are unchanged.

## Insights: dynamic tariff, CO₂, weather

The exporter also records usage **per clock hour** (`hours` in `state.json`; on the first start after the
update it rebuilds the hourly profile of the past from Prometheus) and matches it with free public data,
cached in `data/external.json`:

| Data | Source | Used for |
|---|---|---|
| Day-ahead price DE-LU (15 min → hourly) | [Energy-Charts](https://energy-charts.info) (Fraunhofer ISE; data Bundesnetzagentur / SMARD.de, CC BY 4.0) | what your usage would cost on a dynamic tariff (Tibber, Octopus, …), price for the coming ~36 h, cheapest hour |
| CO₂ intensity of German grid power | Energy-Charts | kg CO₂ per day/week/month, your usage-weighted g/kWh, greenest hour |
| Outdoor temperature | [Open-Meteo](https://open-meteo.com) (CC BY 4.0) | energy vs. temperature per day, average °C per month |

Dynamic price per kWh = spot × (1 + `DYN_VAT_PERCENT`) + `DYN_SURCHARGE_CT`, plus `DYN_BASE_FEE_EUR_YEAR`
prorated — an **estimate**: put the numbers of a real offer for your address into `.env`. Spot price and CO₂
are weighted with your hourly usage; the kWh amount comes from the ledger. Metrics: `shelly_dyn_cost_eur`,
`shelly_co2_kg`, `shelly_outdoor_temperature_avg_celsius` (per period), `shelly_calendar_dyn_cost_eur`,
`shelly_calendar_co2_kg`, `shelly_calendar_temp_celsius`, `shelly_calendar_spot_avg_eur_per_kwh` (per calendar
bucket), `shelly_ahead_dyn_price_eur_per_kwh{slot}`, `shelly_ahead_co2_g_per_kwh{slot}` and the current
`shelly_spot_price_eur_per_kwh`, `shelly_dyn_price_eur_per_kwh`, `shelly_grid_co2_g_per_kwh`,
`shelly_outdoor_temperature_celsius`. Without internet access these are simply missing; everything else keeps working.

## Tariff times used (Infra Fürth price sheet)

NT = Mon–Fri 22:00–06:00, Saturday from 13:00, Sunday and public holidays all day, and always
00:00–06:00. Everything else is HT. Bavarian public holidays (`HOLIDAY_SUBDIV=BY`); 15 August is excluded
by default (only a holiday in some municipalities). If the exporter's HT/NT kWh drift from your meter's
readings, the meter's real switching times differ – change `is_nt()` in `exporter/app.py`.

## Security notes

* The Shelly is read without authentication. If you enable authentication on it, the exporter needs a
  small change (HTTP digest auth).
* `.env` holds your Grafana password and is git-ignored – never commit it. `backup.sh` archives contain it.
* Cost uses the price valid *when the energy was used*: after a price change, edit `.env` and run
  `docker compose up -d`; booked history keeps the old price.
