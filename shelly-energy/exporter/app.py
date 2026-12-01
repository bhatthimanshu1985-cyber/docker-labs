#!/usr/bin/env python3
"""Shelly Pro 3EM -> HT/NT energy + cost exporter.

* Polls the Shelly locally (RPC), no cloud needed.
* Splits the energy counter into HT / NT using the infra fuerth switching times
  (NT: Mon-Fri 22-06, Sat 13-24, Sun + public holidays all day, always 00-06).
* Keeps its own persistent daily ledger, so cost is calculated with the price that
  was valid when the energy was used.
* Serves Prometheus metrics (/metrics) and a PRTG JSON (/prtg), and can push the
  PRTG JSON to a PRTG "HTTP Push Data Advanced" sensor.
"""
import json
import logging
import os
import signal
import threading
import time
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

import holidays
import requests


def env(name, default=None, cast=str):
    v = os.environ.get(name)
    if v is None or v == "":
        if default is None:
            raise SystemExit(f"Missing required setting {name}")
        return default
    return cast(v)


SHELLY_URL = env("SHELLY_URL", "http://192.168.50.143").rstrip("/")
POLL = env("POLL_SECONDS", 10.0, float)
TZ = ZoneInfo(env("TIMEZONE", "Europe/Berlin"))
PRICE_HT = env("PRICE_HT_CT", cast=float) / 100.0      # EUR/kWh, gross
PRICE_NT = env("PRICE_NT_CT", cast=float) / 100.0
BASE_FEE_YEAR = env("BASE_FEE_EUR_YEAR", 0.0, float)    # gross, per year
STATE_FILE = env("STATE_FILE", "/data/state.json")
PORT = env("PORT", 9101, int)
PRTG_PUSH_URL = os.environ.get("PRTG_PUSH_URL", "").strip()
PRTG_PUSH_SECONDS = env("PRTG_PUSH_SECONDS", 60, int)
HOLIDAY_SUBDIV = env("HOLIDAY_SUBDIV", "BY")
CAL_DAYS = env("CALENDAR_DAYS", 62, int)        # how many calendar days/weeks/months the exporter publishes
CAL_WEEKS = env("CALENDAR_WEEKS", 26, int)
CAL_MONTHS = env("CALENDAR_MONTHS", 24, int)
HOLIDAY_EXCLUDE = [x.strip() for x in os.environ.get("HOLIDAY_EXCLUDE", "08-15").split(",") if x.strip()]
# ---- insights: dynamic tariff comparison, CO2, weather (public data, see extdata.py)
EXT_ENABLED = env("INSIGHTS", "on").lower() not in ("off", "0", "false", "no")
LAT, LON = env("LATITUDE", 49.4771, float), env("LONGITUDE", 10.9887, float)     # default: Fuerth
DYN_SURCHARGE = env("DYN_SURCHARGE_CT", 20.0, float) / 100.0   # gross EUR/kWh on top of the spot price (grid fee, levies, tax, margin)
DYN_VAT = env("DYN_VAT_PERCENT", 19.0, float) / 100.0          # VAT applied to the spot price
DYN_BASE_FEE_YEAR = env("DYN_BASE_FEE_EUR_YEAR", BASE_FEE_YEAR + 72.0, float)   # grid base fee + supplier monthly fee
EXT_FILE = env("EXT_FILE", os.path.join(os.path.dirname(STATE_FILE) or ".", "external.json"))
PROM_URL = env("PROM_URL", "http://prometheus:9090")

log = logging.getLogger("shelly-energy")

HOL = holidays.country_holidays("DE", subdiv=HOLIDAY_SUBDIV, years=range(2024, 2041))
for _mmdd in HOLIDAY_EXCLUDE:
    _m, _d = (int(x) for x in _mmdd.split("-"))
    for _y in range(2024, 2041):
        try:
            HOL.pop(date(_y, _m, _d))
        except KeyError:
            pass

LOCK = threading.Lock()
STATE = {"last_wh": None, "last_ts": None, "start_date": None, "days": {}, "hours": {}}   # hours: UTC hour epoch -> kWh
EXT = None   # extdata.ExtData, created in main() when INSIGHTS is on
LATEST = {"up": 0, "ts": 0, "power": {}, "voltage": {}, "current": {}, "counter_kwh": None, "error": "not polled yet"}
STOP = threading.Event()


# ----------------------------------------------------------------- tariff logic
def is_nt(ts):
    """True if the low tariff (NT) applies at epoch second ts."""
    dt = datetime.fromtimestamp(ts, TZ)
    if dt.hour < 6 or dt.hour >= 22:
        return True                      # every day 22-24 and 00-06 is NT
    d = dt.date()
    if d.weekday() == 6 or d in HOL:     # Sunday / public holiday: all day
        return True
    if d.weekday() == 5 and dt.hour >= 13:  # Saturday from 13:00
        return True
    return False


def price_now(ts=None):
    ts = time.time() if ts is None else ts
    return PRICE_NT if is_nt(ts) else PRICE_HT


def new_day():
    return {"ht_kwh": 0.0, "nt_kwh": 0.0, "cost_ht": 0.0, "cost_nt": 0.0}


def accrue(t0, t1, kwh):
    """Spread kWh used between t0 and t1 over hour slices (constant power assumed)."""
    total = t1 - t0
    if total <= 0 or kwh <= 0:
        return
    t = t0
    while t < t1:
        end = min(t1, (int(t // 3600) + 1) * 3600)   # tariff changes only on full hours
        part = kwh * (end - t) / total
        day = datetime.fromtimestamp(t, TZ).date().isoformat()
        rec = STATE["days"].setdefault(day, new_day())
        hk = str(int(t // 3600) * 3600)
        STATE["hours"][hk] = STATE["hours"].get(hk, 0.0) + part
        if is_nt(t):
            rec["nt_kwh"] += part
            rec["cost_nt"] += part * PRICE_NT
        else:
            rec["ht_kwh"] += part
            rec["cost_ht"] += part * PRICE_HT
        t = end


# ------------------------------------------------------------------ aggregation
def days_in_year(y):
    return 366 if (y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)) else 365


def parsed_days():
    return [(date.fromisoformat(k), r) for k, r in STATE["days"].items()]


def insight_days():
    """Per local day from the hourly ledger + external data:
    [kWh with known spot price, spot cost EUR (net), kWh with known CO2 intensity, CO2 g, temp sum, temp count]."""
    out = {}
    if EXT is None:
        return out
    day_of = lambda h: datetime.fromtimestamp(h, TZ).date()
    for k, kwh in STATE["hours"].items():
        h = int(k)
        r = out.setdefault(day_of(h), [0.0, 0.0, 0.0, 0.0, 0.0, 0])
        p, c = EXT.get("price", h), EXT.co2_at(h)
        if p is not None:
            r[0] += kwh
            r[1] += kwh * p / 1000.0
        if c is not None:
            r[2] += kwh
            r[3] += kwh * c
    now_h = int(time.time() // 3600) * 3600
    for h, t in list(EXT.d["temp"].items()):
        if h <= now_h:
            r = out.setdefault(day_of(h), [0.0, 0.0, 0.0, 0.0, 0.0, 0])
            r[4] += t
            r[5] += 1
    return out


def period_sum(a, b, today, frac_today, days=None, ins=None):
    out = {"ht_kwh": 0.0, "nt_kwh": 0.0, "cost_ht": 0.0, "cost_nt": 0.0}
    for d, r in (days if days is not None else parsed_days()):
        if a <= d <= b:
            for f in out:
                out[f] += r[f]
    base = dyn_base = 0.0
    agg = [0.0, 0.0, 0.0, 0.0, 0.0, 0]
    start = max(a, date.fromisoformat(STATE["start_date"])) if STATE["start_date"] else a
    d = start
    while d <= b:
        share = frac_today if d == today else 1.0
        base += BASE_FEE_YEAR / days_in_year(d.year) * share
        dyn_base += DYN_BASE_FEE_YEAR / days_in_year(d.year) * share
        for i, v in enumerate((ins or {}).get(d, ())):
            agg[i] += v
        d += timedelta(days=1)
    out["kwh"] = out["ht_kwh"] + out["nt_kwh"]
    out["base"] = base
    out["cost_total"] = out["cost_ht"] + out["cost_nt"] + base
    # insights: hourly usage profile weights the spot price / CO2 intensity, the ledger gives the amount
    spot = agg[1] / agg[0] if agg[0] > 0 else None
    out["spot_avg"] = spot
    out["dyn_energy"] = out["kwh"] * (spot * (1 + DYN_VAT) + DYN_SURCHARGE) if spot is not None else None
    out["dyn_base"] = dyn_base
    out["dyn_total"] = out["dyn_energy"] + dyn_base if spot is not None else None
    out["co2_kg"] = out["kwh"] * agg[3] / agg[2] / 1000.0 if agg[2] > 0 else None
    out["temp"] = agg[4] / agg[5] if agg[5] else None
    return out


def month_start(d, back=0):
    """First day of the month `back` months before d's month (negative = later)."""
    idx = d.year * 12 + d.month - 1 - back
    return date(idx // 12, idx % 12 + 1, 1)


def calendar(today, frac, start, days, ins=None):
    """Exact calendar buckets (local time) from the ledger: (bucket, label, sums), newest first."""
    out = []
    for i in range(CAL_DAYS):
        d = today - timedelta(days=i)
        if d < start:
            break
        out.append(("day", d.isoformat(), period_sum(d, d, today, frac, days, ins)))
    monday = today - timedelta(days=today.weekday())
    for i in range(CAL_WEEKS):
        a = monday - timedelta(weeks=i)
        if a + timedelta(days=6) < start:
            break
        y, w, _ = a.isocalendar()
        out.append(("week", f"{y}-W{w:02d}", period_sum(a, min(a + timedelta(days=6), today), today, frac, days, ins)))
    for i in range(CAL_MONTHS):
        a = month_start(today, i)
        b = month_start(today, i - 1) - timedelta(days=1)
        if b < start:
            break
        out.append(("month", a.strftime("%Y-%m"), period_sum(a, min(b, today), today, frac, days, ins)))
    for y in range(today.year, start.year - 1, -1):
        out.append(("year", str(y), period_sum(date(y, 1, 1), min(date(y, 12, 31), today), today, frac, days, ins)))
    return out


def forecast(p, a, b, today, frac, start):
    """Projected total cost of the period a..b: energy cost so far extrapolated + full base fee."""
    first = max(a, start)
    elapsed = (today - first).days + frac
    if elapsed < 1 / 24:
        return None
    span = (b - first).days + 1
    base_full = sum(BASE_FEE_YEAR / days_in_year((first + timedelta(days=i)).year) for i in range(span))
    return (p["cost_ht"] + p["cost_nt"]) / elapsed * span + base_full


def snapshot(now=None):
    now = now or datetime.now(TZ)
    today = now.date()
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    frac = (now - midnight).total_seconds() / 86400.0
    first_this_month = today.replace(day=1)
    last_prev_month = first_this_month - timedelta(days=1)
    monday = today - timedelta(days=today.weekday())
    start = date.fromisoformat(STATE["start_date"]) if STATE["start_date"] else today
    with LOCK:
        days = parsed_days()
        ins = insight_days()
        ps = lambda a, b: period_sum(a, b, today, frac, days, ins)
        periods = {
            "today": ps(today, today),
            "yesterday": ps(today - timedelta(days=1), today - timedelta(days=1)),
            "month": ps(first_this_month, today),
            "last_month": ps(last_prev_month.replace(day=1), last_prev_month),
            "year": ps(today.replace(month=1, day=1), today),
            "total": ps(start, today),
            "week": ps(monday, today),
            "last_week": ps(monday - timedelta(days=7), monday - timedelta(days=1)),
        }
        cal = calendar(today, frac, start, days, ins)
        latest = dict(LATEST)
    fc = {"month": forecast(periods["month"], first_this_month, month_start(today, -1) - timedelta(days=1), today, frac, start),
          "year": forecast(periods["year"], date(today.year, 1, 1), date(today.year, 12, 31), today, frac, start)}
    return {"periods": periods, "calendar": cal, "forecast": fc, "latest": latest,
            "nt": is_nt(now.timestamp()), "price": price_now(now.timestamp()),
            "ext_now": EXT.now() if EXT else None, "ahead": EXT.ahead(36) if EXT else []}


def dyn_price(spot_eur_mwh):
    """Estimated gross EUR/kWh on a dynamic tariff for a given day-ahead price."""
    return spot_eur_mwh / 1000.0 * (1 + DYN_VAT) + DYN_SURCHARGE


# ---------------------------------------------------------------------- polling
def load_state():
    try:
        with open(STATE_FILE) as f:
            STATE.update(json.load(f))
        log.info("Loaded state: %d days, last counter %s Wh", len(STATE["days"]), STATE["last_wh"])
    except FileNotFoundError:
        log.info("No state file yet, starting fresh")
    except Exception as e:  # corrupt file: keep a copy, start clean
        log.error("State unreadable (%s), moving it aside", e)
        os.replace(STATE_FILE, STATE_FILE + ".broken")


def save_state():
    tmp = STATE_FILE + ".tmp"
    with LOCK:
        data = json.dumps(STATE)
    os.makedirs(os.path.dirname(STATE_FILE) or ".", exist_ok=True)
    with open(tmp, "w") as f:
        f.write(data)
    os.replace(tmp, STATE_FILE)


def poll_once():
    r = requests.get(f"{SHELLY_URL}/rpc/Shelly.GetStatus", timeout=5)
    r.raise_for_status()
    j = r.json()
    em, ed = j["em:0"], j["emdata:0"]
    wh = float(ed["total_act"])
    now = time.time()
    with LOCK:
        if STATE["start_date"] is None:
            STATE["start_date"] = datetime.fromtimestamp(now, TZ).date().isoformat()
        last_wh, last_ts = STATE["last_wh"], STATE["last_ts"]
        if last_wh is not None:
            delta = wh - last_wh
            if delta < 0:
                log.warning("Counter went backwards (%.2f -> %.2f Wh), re-baselining", last_wh, wh)
            else:
                accrue(last_ts, now, delta / 1000.0)
        STATE["last_wh"], STATE["last_ts"] = wh, now
        LATEST.update(
            up=1, ts=now, error="", counter_kwh=wh / 1000.0,
            power={"total": em["total_act_power"], **{p: em[f"{p}_act_power"] for p in "abc"}},
            voltage={p: em[f"{p}_voltage"] for p in "abc"},
            current={"total": em["total_current"], **{p: em[f"{p}_current"] for p in "abc"}},
        )


def poll_loop():
    last_save = 0
    while not STOP.is_set():
        try:
            poll_once()
        except Exception as e:
            with LOCK:
                LATEST.update(up=0, error=str(e))
            log.warning("Poll failed: %s", e)
        if time.time() - last_save > 30:
            try:
                save_state()
                last_save = time.time()
            except Exception as e:
                log.error("Saving state failed: %s", e)
        STOP.wait(POLL)


# ---------------------------------------------------------------------- outputs
def prometheus_text():
    s = snapshot()
    L = s["latest"]
    out = []

    def g(name, help_, rows):
        out.append(f"# HELP {name} {help_}")
        out.append(f"# TYPE {name} gauge")
        for labels, val in rows:
            lab = ",".join(f'{k}="{v}"' for k, v in labels.items())
            out.append(f"{name}{{{lab}}} {val}" if lab else f"{name} {val}")

    g("shelly_up", "1 if the last poll of the Shelly worked", [({}, L["up"])])
    g("shelly_power_watts", "Active power", [({"phase": k}, v) for k, v in L["power"].items()])
    g("shelly_voltage_volts", "Voltage", [({"phase": k}, v) for k, v in L["voltage"].items()])
    g("shelly_current_amps", "Current", [({"phase": k}, v) for k, v in L["current"].items()])
    if L["counter_kwh"] is not None:
        g("shelly_counter_kwh", "Raw lifetime counter of the device", [({}, round(L["counter_kwh"], 3))])
    g("shelly_tariff_nt", "1 if low tariff (NT) is active now", [({}, int(s["nt"]))])
    g("shelly_price_eur_per_kwh", "Price per kWh that applies now", [({}, round(s["price"], 5))])
    e_rows, c_rows = [], []
    for p, v in s["periods"].items():
        e_rows += [({"period": p, "tariff": "ht"}, round(v["ht_kwh"], 4)), ({"period": p, "tariff": "nt"}, round(v["nt_kwh"], 4))]
        c_rows += [({"period": p, "component": "ht"}, round(v["cost_ht"], 4)),
                   ({"period": p, "component": "nt"}, round(v["cost_nt"], 4)),
                   ({"period": p, "component": "base"}, round(v["base"], 4)),
                   ({"period": p, "component": "total"}, round(v["cost_total"], 4))]
    g("shelly_energy_kwh", "Energy per period and tariff (period=total is monotonic since tracking started)", e_rows)
    g("shelly_cost_eur", "Cost per period (total = energy + prorated base fee)", c_rows)
    ce_rows, cc_rows = [], []
    for bucket, label, v in s["calendar"]:
        k = {"bucket": bucket, "label": label}
        ce_rows += [({**k, "tariff": "ht"}, round(v["ht_kwh"], 4)), ({**k, "tariff": "nt"}, round(v["nt_kwh"], 4))]
        cc_rows += [({**k, "component": c}, round(v[f], 4))
                    for c, f in (("ht", "cost_ht"), ("nt", "cost_nt"), ("base", "base"), ("total", "cost_total"))]
    g("shelly_calendar_energy_kwh", "Energy per calendar day/week/month/year (local time, from the ledger)", ce_rows)
    g("shelly_calendar_cost_eur", "Cost per calendar day/week/month/year incl. prorated base fee", cc_rows)
    g("shelly_forecast_cost_eur", "Projected total cost of the current month/year at the usage rate so far",
      [({"period": p}, round(v, 2)) for p, v in s["forecast"].items() if v is not None])
    if EXT is not None:
        insights_metrics(s, g)
    return "\n".join(out) + "\n"


def insights_metrics(s, g):
    n = s["ext_now"]
    if n["price"] is not None:
        g("shelly_spot_price_eur_per_kwh", "Day-ahead wholesale price now (net, bidding zone DE-LU)", [({}, round(n["price"] / 1000, 5))])
        g("shelly_dyn_price_eur_per_kwh", "Estimated gross price per kWh on a dynamic tariff now", [({}, round(dyn_price(n["price"]), 5))])
    if n["co2"] is not None:
        g("shelly_grid_co2_g_per_kwh", "CO2 intensity of German grid electricity now (actual, else forecast)", [({}, round(n["co2"], 1))])
    if n["temp"] is not None:
        g("shelly_outdoor_temperature_celsius", "Outdoor temperature now (Open-Meteo)", [({}, round(n["temp"], 1))])
    rows = lambda key, nd: [({"period": p}, round(v[key], nd)) for p, v in s["periods"].items() if v[key] is not None]
    g("shelly_dyn_cost_eur", "What the period would have cost on a dynamic tariff (energy + base fee, estimate)", rows("dyn_total", 4))
    g("shelly_co2_kg", "CO2 emitted for the electricity used in the period", rows("co2_kg", 3))
    g("shelly_outdoor_temperature_avg_celsius", "Mean outdoor temperature in the period", rows("temp", 2))
    cal = lambda key, nd: [({"bucket": b, "label": l}, round(v[key], nd)) for b, l, v in s["calendar"] if v[key] is not None]
    g("shelly_calendar_dyn_cost_eur", "Cost per calendar period on a dynamic tariff (energy + base fee, estimate)", cal("dyn_total", 4))
    g("shelly_calendar_spot_avg_eur_per_kwh", "Usage-weighted average day-ahead price per calendar period (net)", cal("spot_avg", 5))
    g("shelly_calendar_co2_kg", "CO2 emitted per calendar period", cal("co2_kg", 3))
    g("shelly_calendar_temp_celsius", "Mean outdoor temperature per calendar period", cal("temp", 2))
    slot = lambda h: datetime.fromtimestamp(h, TZ).strftime("%Y-%m-%d %H:00")
    hx = lambda h: {"slot": slot(h), "x": datetime.fromtimestamp(h, TZ).strftime("%d. %H h")}   # x = short axis label
    ahead = s["ahead"]
    g("shelly_ahead_dyn_price_eur_per_kwh", "Dynamic tariff price (estimate) for the coming hours",
      [(hx(h), round(dyn_price(p), 5)) for h, p, _ in ahead if p is not None])
    g("shelly_ahead_co2_g_per_kwh", "Grid CO2 intensity forecast for the coming hours", [(hx(h), round(c, 1)) for h, _, c in ahead if c is not None])
    priced = [(h, p) for h, p, _ in ahead if p is not None]
    if priced:
        h, p = min(priced, key=lambda x: x[1])
        g("shelly_cheapest_hour_dyn_price_eur_per_kwh", "Cheapest coming hour on a dynamic tariff", [({"slot": slot(h)}, round(dyn_price(p), 5))])
    green = [(h, c) for h, _, c in ahead if c is not None]
    if green:
        h, c = min(green, key=lambda x: x[1])
        g("shelly_greenest_hour_co2_g_per_kwh", "Coming hour with the lowest grid CO2 intensity (forecast)", [({"slot": slot(h)}, round(c, 1))])


def prtg_payload():
    s = snapshot()
    P, L = s["periods"], s["latest"]

    def ch(name, value, unit):
        return {"channel": name, "value": round(float(value), 4), "unit": "Custom", "customunit": unit, "float": 1}

    res = [ch("Power total", L["power"].get("total", 0), "W")]
    res += [ch(f"Power L{i + 1}", L["power"].get(p, 0), "W") for i, p in enumerate("abc")]
    res += [ch("Tariff NT active", int(s["nt"]), "1=NT"), ch("Price now", s["price"], "EUR/kWh")]
    res += [ch("Today HT", P["today"]["ht_kwh"], "kWh"), ch("Today NT", P["today"]["nt_kwh"], "kWh"),
            ch("Today energy", P["today"]["kwh"], "kWh"), ch("Today cost", P["today"]["cost_total"], "EUR")]
    res += [ch("Yesterday energy", P["yesterday"]["kwh"], "kWh"), ch("Yesterday cost", P["yesterday"]["cost_total"], "EUR")]
    res += [ch("Month energy", P["month"]["kwh"], "kWh"), ch("Month cost", P["month"]["cost_total"], "EUR")]
    res += [ch("Last month energy", P["last_month"]["kwh"], "kWh"), ch("Last month cost", P["last_month"]["cost_total"], "EUR")]
    res += [ch("Year energy", P["year"]["kwh"], "kWh"), ch("Year cost", P["year"]["cost_total"], "EUR")]
    text = f"{'NT' if s['nt'] else 'HT'} | {L['power'].get('total', 0):.0f} W | today {P['today']['kwh']:.2f} kWh / {P['today']['cost_total']:.2f} EUR"
    if not L["up"]:
        text = "Shelly not reachable: " + L["error"]
    return {"prtg": {"result": res, "text": text}}


def push_loop():
    while not STOP.wait(PRTG_PUSH_SECONDS):
        try:
            r = requests.post(PRTG_PUSH_URL, json=prtg_payload(), timeout=10)
            if r.status_code != 200:
                log.warning("PRTG push got HTTP %s: %s", r.status_code, r.text[:200])
        except Exception as e:
            log.warning("PRTG push failed: %s", e)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            if self.path.startswith("/metrics"):
                body, ctype = prometheus_text().encode(), "text/plain; version=0.0.4"
            elif self.path.startswith("/prtg"):
                body, ctype = json.dumps(prtg_payload(), indent=1).encode(), "application/json"
            elif self.path.startswith("/healthz"):
                body, ctype = b"ok\n", "text/plain"
            else:
                self.send_error(404)
                return
        except Exception as e:
            log.exception("handler error")
            self.send_error(500)   # details are in the container log, not in the response
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def backfill_hours():
    """One-off: rebuild the hourly usage profile for the time before hourly tracking from Prometheus history."""
    with LOCK:
        start, first_live = STATE["start_date"], min((int(k) for k in STATE["hours"]), default=None)
    end = first_live or int(time.time() // 3600) * 3600
    t0 = int(datetime.fromisoformat(start).replace(tzinfo=TZ).timestamp()) // 3600 * 3600 + 3600 if start else end
    res = {}
    if end > t0:
        q = 'sum(increase(shelly_energy_kwh{period="total"}[1h]))'
        for a in range(t0, end + 1, 10000 * 3600):
            r = requests.get(f"{PROM_URL}/api/v1/query_range", timeout=60,
                             params={"query": q, "start": a, "end": min(end, a + 9999 * 3600), "step": 3600})
            r.raise_for_status()
            for series in r.json()["data"]["result"]:
                for ts, v in series["values"]:
                    h = int(float(ts)) - 3600          # sample at T = usage in [T-1h, T)
                    if float(v) >= 0 and (first_live is None or h < first_live):
                        res[str(h)] = float(v)
    with LOCK:
        for k, v in res.items():
            STATE["hours"].setdefault(k, v)
        STATE["hours_backfilled"] = True
    log.info("Hourly profile backfilled from Prometheus: %d hours", len(res))


def ext_loop():
    while not STOP.is_set():
        with LOCK:
            start = STATE["start_date"]
        first = int(datetime.fromisoformat(start).replace(tzinfo=TZ).timestamp()) if start else int(time.time()) - 86400
        EXT.refresh(first)
        if not STATE.get("hours_backfilled") and not STOP.wait(30):   # give Prometheus time to start
            try:
                backfill_hours()
            except Exception as e:
                log.warning("Hourly backfill from Prometheus failed (retrying later): %s", e)
        STOP.wait(1800)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log.info("Shelly %s | HT %.2f ct | NT %.2f ct | base fee %.2f EUR/yr | PRTG push %s",
             SHELLY_URL, PRICE_HT * 100, PRICE_NT * 100, BASE_FEE_YEAR, "on" if PRTG_PUSH_URL else "off")
    load_state()
    global EXT
    if EXT_ENABLED:
        from extdata import ExtData
        EXT = ExtData(EXT_FILE, LAT, LON, tz=TZ)
        log.info("Insights on: dynamic tariff = spot x %.2f + %.2f ct, base %.2f EUR/yr; weather at %.3f,%.3f",
                 1 + DYN_VAT, DYN_SURCHARGE * 100, DYN_BASE_FEE_YEAR, LAT, LON)
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    threads = [threading.Thread(target=srv.serve_forever, daemon=True),
               threading.Thread(target=poll_loop, daemon=True)]
    if PRTG_PUSH_URL:
        threads.append(threading.Thread(target=push_loop, daemon=True))
    if EXT is not None:
        threads.append(threading.Thread(target=ext_loop, daemon=True))
    for t in threads:
        t.start()
    signal.signal(signal.SIGTERM, lambda *a: STOP.set())
    signal.signal(signal.SIGINT, lambda *a: STOP.set())
    STOP.wait()
    srv.shutdown()
    save_state()
    log.info("Stopped, state saved")


if __name__ == "__main__":
    main()
