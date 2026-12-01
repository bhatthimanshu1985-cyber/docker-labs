#!/usr/bin/env python3
"""One-off backfill from the Shelly's own 1-minute history.

Run inside the exporter image while the exporter is STOPPED:
  1. adds the history (before the exporter's first sample) to the daily ledger (state.json)
  2. writes /data/hist.om (OpenMetrics) so Prometheus/Grafana graphs get the same history

Usage: python backfill.py [cutoff_epoch]
  cutoff defaults to the first sample Prometheus has for shelly_up.
"""
import csv
import io
import json
import os
import shutil
import sys
from datetime import datetime, timedelta

import requests

import app  # reuses tariff logic, prices, holidays, state helpers

PROM = os.environ.get("PROM_URL", "http://prometheus:9090")
OUT = os.environ.get("OM_OUT", "/data/hist.om")
JOB, INSTANCE = "shelly-energy", "exporter:9101"
CHUNK = 2 * 86400


def first_prom_sample():
    q = "min_over_time(timestamp(shelly_up)[30d:15s])"
    r = requests.get(f"{PROM}/api/v1/query", params={"query": q}, timeout=30).json()
    return int(float(r["data"]["result"][0]["value"][1]))


def fetch_rows(start, end):
    rows = {}
    t = start
    while t < end:
        e = min(end, t + CHUNK)
        url = f"{app.SHELLY_URL}/emdata/0/data.csv"
        r = requests.get(url, params={"add_keys": "true", "ts": t, "end_ts": e}, timeout=120)
        r.raise_for_status()
        for row in csv.DictReader(io.StringIO(r.text)):
            ts = int(row["timestamp"])
            if start <= ts < end:
                rows[ts] = (float(row["a_total_act_energy"]), float(row["b_total_act_energy"]),
                            float(row["c_total_act_energy"]))
        print(f"fetched to {datetime.fromtimestamp(e, app.TZ):%Y-%m-%d %H:%M}, rows so far {len(rows)}", flush=True)
        t = e
    return rows


def main():
    cutoff = int(sys.argv[1]) if len(sys.argv) > 1 else first_prom_sample()
    app.load_state()
    if app.STATE.get("backfill_to"):
        raise SystemExit("backfill already done, refusing to run twice")
    info = requests.get(f"{app.SHELLY_URL}/rpc/EMData.GetRecords", params={"id": 0}, timeout=30).json()
    start = min(b["ts"] for b in info["data_blocks"])
    print("history from", datetime.fromtimestamp(start, app.TZ), "to cutoff", datetime.fromtimestamp(cutoff, app.TZ))
    rows = fetch_rows(start, cutoff)
    tss = sorted(t for t in rows if t + 60 <= cutoff)
    if not tss:
        raise SystemExit("no history rows found")

    first_day = datetime.fromtimestamp(tss[0], app.TZ).date()
    series = {k: [] for k in ["ht", "nt", "c_ht", "c_nt", "c_base", "c_tot", "p_total", "p_a", "p_b", "p_c"]}
    ht = nt = cht = cnt = 0.0
    base = 0.0
    cur_day = first_day
    day_fee = lambda d: app.BASE_FEE_YEAR / app.days_in_year(d.year)
    ledger_add = {}
    last_base = 0.0
    for ts in tss:
        a, b, c = rows[ts]
        kwh = (a + b + c) / 1000.0
        end = ts + 60
        dt = datetime.fromtimestamp(ts, app.TZ)
        d = dt.date()
        while cur_day < d:                      # completed days -> full base fee
            base += day_fee(cur_day)
            cur_day += timedelta(days=1)
        rec = ledger_add.setdefault(d.isoformat(), app.new_day())
        if app.is_nt(ts):
            nt += kwh; cnt += kwh * app.PRICE_NT
            rec["nt_kwh"] += kwh; rec["cost_nt"] += kwh * app.PRICE_NT
        else:
            ht += kwh; cht += kwh * app.PRICE_HT
            rec["ht_kwh"] += kwh; rec["cost_ht"] += kwh * app.PRICE_HT
        midnight = datetime(d.year, d.month, d.day, tzinfo=app.TZ)
        frac = (end - midnight.timestamp()) / 86400.0      # real elapsed time (DST safe)
        base_now = max(base + day_fee(d) * min(frac, 1.0), last_base)   # keep monotonic for Prometheus
        last_base = base_now
        for k, v in (("ht", ht), ("nt", nt), ("c_ht", cht), ("c_nt", cnt), ("c_base", base_now),
                     ("c_tot", cht + cnt + base_now)):
            series[k].append((end, v))
        for k, v in (("p_total", a + b + c), ("p_a", a), ("p_b", b), ("p_c", c)):
            series[k].append((end, v * 60.0))   # Wh in one minute -> average W

    # ---- OpenMetrics file for Prometheus
    lab = f'job="{JOB}",instance="{INSTANCE}"'
    spec = [
        ("shelly_energy_kwh", f'period="total",tariff="ht",{lab}', "ht"),
        ("shelly_energy_kwh", f'period="total",tariff="nt",{lab}', "nt"),
        ("shelly_cost_eur", f'period="total",component="ht",{lab}', "c_ht"),
        ("shelly_cost_eur", f'period="total",component="nt",{lab}', "c_nt"),
        ("shelly_cost_eur", f'period="total",component="base",{lab}', "c_base"),
        ("shelly_cost_eur", f'period="total",component="total",{lab}', "c_tot"),
        ("shelly_power_watts", f'phase="total",{lab}', "p_total"),
        ("shelly_power_watts", f'phase="a",{lab}', "p_a"),
        ("shelly_power_watts", f'phase="b",{lab}', "p_b"),
        ("shelly_power_watts", f'phase="c",{lab}', "p_c"),
    ]
    seen = set()
    with open(OUT, "w") as f:
        for name, labels, key in spec:
            if name not in seen:
                f.write(f"# TYPE {name} gauge\n")
                seen.add(name)
            for t, v in series[key]:
                f.write(f"{name}{{{labels}}} {v:.5f} {t}\n")
        f.write("# EOF\n")
    print("wrote", OUT, "samples per series", len(tss))

    # ---- ledger (state.json): backup, then add
    shutil.copy(app.STATE_FILE, app.STATE_FILE + ".pre-backfill") if os.path.exists(app.STATE_FILE) else None
    for day, add in ledger_add.items():
        rec = app.STATE["days"].setdefault(day, app.new_day())
        for k, v in add.items():
            rec[k] += v
    cur = app.STATE.get("start_date")
    app.STATE["start_date"] = min(first_day.isoformat(), cur) if cur else first_day.isoformat()
    app.STATE["backfill_to"] = cutoff
    app.save_state()
    print(f"ledger updated: +{ht + nt:.2f} kWh (HT {ht:.2f}, NT {nt:.2f}), energy cost {cht + cnt:.2f} EUR, "
          f"start_date {app.STATE['start_date']}")


if __name__ == "__main__":
    main()
