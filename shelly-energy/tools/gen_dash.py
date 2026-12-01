"""Generates grafana/dashboards/energy.json.  Run:  python tools/gen_dash.py

Daily / weekly / monthly / yearly figures come from the exporter's ledger (shelly_calendar_* metrics, exact local
calendar periods incl. prorated base fee) instead of Prometheus increase(), which aligns days to UTC and labels each
bar with the END of its window (bars appeared one day late)."""
import json, os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DS = {"type": "prometheus", "uid": "prometheus"}
HT, NT, BASE = "orange", "blue", "#8e8e8e"
pid = [0]


def nid():
    pid[0] += 1
    return pid[0]


def color(name, c):
    return {"matcher": {"id": "byName", "options": name}, "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": c}}]}


def stat(title, expr, x, y, unit, decimals=None, w=4, mappings=None, color_="blue", desc=None):
    p = {"id": nid(), "type": "stat", "title": title, "datasource": DS, "gridPos": {"x": x, "y": y, "w": w, "h": 4},
         "targets": [{"datasource": DS, "expr": expr, "refId": "A", "instant": True}],
         "options": {"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "value", "graphMode": "none", "textMode": "value"},
         "fieldConfig": {"defaults": {"unit": unit, "color": {"mode": "fixed", "fixedColor": color_}, "mappings": mappings or []}, "overrides": []}}
    if decimals is not None:
        p["fieldConfig"]["defaults"]["decimals"] = decimals
    if desc:
        p["description"] = desc
    return p


def row(title, y):
    return {"id": nid(), "type": "row", "title": title, "collapsed": False, "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []}


def timeseries(title, targets, x, y, w, h, unit, bars=False, stack=False, interval=None, time_from=None, overrides=None, decimals=None, desc=None):
    p = {"id": nid(), "type": "timeseries", "title": title, "datasource": DS, "gridPos": {"x": x, "y": y, "w": w, "h": h},
         "targets": [{"datasource": DS, "expr": e, "legendFormat": l, "refId": chr(65 + i)} for i, (e, l) in enumerate(targets)],
         "fieldConfig": {"defaults": {"unit": unit, "custom": {"drawStyle": "bars" if bars else "line", "fillOpacity": 80 if bars else 15,
                                                                "lineWidth": 1, "barAlignment": -1 if bars else 0, "showPoints": "never",
                                                                "stacking": {"mode": "normal" if stack else "none", "group": "A"}}},
                         "overrides": overrides or []},
         "options": {"legend": {"displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "multi", "sort": "none"}}}
    if decimals is not None:
        p["fieldConfig"]["defaults"]["decimals"] = decimals
    if interval:
        p["interval"] = interval
    if time_from:
        p["timeFrom"] = time_from
    if desc:
        p["description"] = desc
    return p


def merged(queries, sort_desc=False, rename=None, hide=("Time", "label")):
    """Instant table queries joined on their labels, sorted by the calendar label, helper columns hidden."""
    targets = [{"datasource": DS, "expr": e, "refId": chr(65 + i), "instant": True, "range": False, "format": "table"}
               for i, e in enumerate(queries)]
    transforms = [{"id": "merge", "options": {}},
                  {"id": "sortBy", "options": {"sort": [{"field": "label", "desc": sort_desc}]}},
                  {"id": "organize", "options": {"excludeByName": {h: True for h in hide}, "renameByName": rename or {}}}]
    return targets, transforms


def short(expr, bucket):
    """Adds a readable x-axis label column 'x' (day 30.11. / week W48 / month 11/2026)."""
    rx = {"day": ("$3.$2.", r"(\\d{4})-(\\d{2})-(\\d{2})"), "week": ("$2", r"(\\d{4})-(W\\d{2})"),
          "month": ("$2/$1", r"(\\d{4})-(\\d{2})"), "year": ("$1", r"(\\d{4})")}[bucket]
    return f'label_replace({expr}, "x", "{rx[0]}", "label", "{rx[1]}")'


def cal_sum(metric, bucket, sel):
    return f'sum by (label) ({metric}{{bucket="{bucket}",{sel}}})'


def bars(title, bucket, kind, x, y, w, h, n_desc=None):
    if kind == "energy":
        q = [short(cal_sum("shelly_calendar_energy_kwh", bucket, 'tariff="ht"'), bucket),
             short(cal_sum("shelly_calendar_energy_kwh", bucket, 'tariff="nt"'), bucket)]
        names, unit, cols = {"Value #A": "HT (day)", "Value #B": "NT (night)"}, "kwatth", [("HT (day)", HT), ("NT (night)", NT)]
    else:
        q = [short(cal_sum("shelly_calendar_cost_eur", bucket, 'component="ht"'), bucket),
             short(cal_sum("shelly_calendar_cost_eur", bucket, 'component="nt"'), bucket),
             short(cal_sum("shelly_calendar_cost_eur", bucket, 'component="base"'), bucket)]
        names, unit = {"Value #A": "HT energy", "Value #B": "NT energy", "Value #C": "Base fee"}, "currencyEUR"
        cols = [("HT energy", HT), ("NT energy", NT), ("Base fee", BASE)]
    targets, transforms = merged(q, rename=names)
    if n_desc:   # limit bars: keep the newest n (sorted desc, then limited, then re-sorted asc)
        transforms = [transforms[0], {"id": "sortBy", "options": {"sort": [{"field": "label", "desc": True}]}},
                      {"id": "limit", "options": {"limitField": n_desc}},
                      {"id": "sortBy", "options": {"sort": [{"field": "label", "desc": False}]}}, transforms[2]]
    return {"id": nid(), "type": "barchart", "title": title, "datasource": DS, "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "targets": targets, "transformations": transforms,
            "fieldConfig": {"defaults": {"unit": unit, "decimals": 2 if unit == "currencyEUR" else 1,
                                         "custom": {"fillOpacity": 85, "lineWidth": 0, "gradientMode": "none"}},
                            "overrides": [color(n, c) for n, c in cols]},
            "options": {"xField": "x", "stacking": "normal", "showValue": "never", "barWidth": 0.8, "groupWidth": 0.7,
                        "xTickLabelRotation": -45 if bucket == "day" else 0, "xTickLabelSpacing": 0,
                        "legend": {"displayMode": "list", "placement": "bottom", "calcs": ["sum"]},
                        "tooltip": {"mode": "multi", "sort": "none"}}}


def table(title, bucket, x, y, w, h, first_col):
    e = lambda sel: cal_sum("shelly_calendar_energy_kwh", bucket, sel)
    c = lambda sel: cal_sum("shelly_calendar_cost_eur", bucket, sel)
    q = [e('tariff="ht"'), e('tariff="nt"'), e('tariff=~"ht|nt"'),
         c('component="ht"'), c('component="nt"'), c('component="base"'), c('component="total"'),
         c('component=~"ht|nt"') + " / " + e('tariff=~"ht|nt"'),
         e('tariff="nt"') + " / " + e('tariff=~"ht|nt"')]
    names = {"label": first_col, "Value #A": "HT kWh", "Value #B": "NT kWh", "Value #C": "Total kWh", "Value #D": "HT €",
             "Value #E": "NT €", "Value #F": "Base fee €", "Value #G": "Total €", "Value #H": "Avg €/kWh", "Value #I": "NT share"}
    targets, transforms = merged(q, sort_desc=True, rename=names, hide=("Time",))
    unit = lambda col, u, d: {"matcher": {"id": "byName", "options": col}, "properties": [{"id": "unit", "value": u}, {"id": "decimals", "value": d}]}
    ov = [unit(c, "kwatth", 1) for c in ("HT kWh", "NT kWh", "Total kWh")] + \
         [unit(c, "currencyEUR", 2) for c in ("HT €", "NT €", "Base fee €", "Total €")] + \
         [unit("Avg €/kWh", "currencyEUR", 4), unit("NT share", "percentunit", 0),
          {"matcher": {"id": "byName", "options": "Total €"},
           "properties": [{"id": "custom.cellOptions", "value": {"type": "color-text"}}, {"id": "color", "value": {"mode": "fixed", "fixedColor": "orange"}}]},
          {"matcher": {"id": "byName", "options": "Total kWh"},
           "properties": [{"id": "custom.cellOptions", "value": {"type": "color-text"}}, {"id": "color", "value": {"mode": "fixed", "fixedColor": "blue"}}]}]
    return {"id": nid(), "type": "table", "title": title, "datasource": DS, "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "targets": targets, "transformations": transforms,
            "fieldConfig": {"defaults": {"custom": {"align": "right"}}, "overrides": ov},
            "options": {"showHeader": True, "cellHeight": "sm", "footer": {"show": False}}}


nt_map = [{"type": "value", "options": {"0": {"text": "HT (day)", "color": "orange"}, "1": {"text": "NT (night)", "color": "blue"}}}]
P = lambda period: f'sum(shelly_energy_kwh{{period="{period}"}})'
C = lambda period: f'shelly_cost_eur{{period="{period}",component="total"}}'
y = 0
panels = [
    row("Now", y),
    stat("Power now", 'shelly_power_watts{phase="total"}', 0, 1, "watt", 0, color_="green"),
    stat("Tariff now", "shelly_tariff_nt", 4, 1, "none", mappings=nt_map),
    stat("Price now", "shelly_price_eur_per_kwh", 8, 1, "currencyEUR", 4, color_="purple"),
    stat("Today", P("today"), 12, 1, "kwatth", 2),
    stat("Today cost", C("today"), 16, 1, "currencyEUR", 2, color_="orange", desc="Energy cost + base fee prorated to the current time"),
    stat("Yesterday cost", C("yesterday"), 20, 1, "currencyEUR", 2, color_="orange"),
    stat("This week", P("week"), 0, 5, "kwatth", 1, w=3),
    stat("Week cost", C("week"), 3, 5, "currencyEUR", 2, w=3, color_="orange"),
    stat("Last week cost", C("last_week"), 6, 5, "currencyEUR", 2, w=3, color_="orange"),
    stat("This month", P("month"), 9, 5, "kwatth", 1, w=3),
    stat("Month cost", C("month"), 12, 5, "currencyEUR", 2, w=3, color_="orange"),
    stat("Month forecast", 'shelly_forecast_cost_eur{period="month"}', 15, 5, "currencyEUR", 0, w=3, color_="red",
         desc="Expected total for this month: energy cost so far extrapolated to the full month + full monthly base fee"),
    stat("Year cost", C("year"), 18, 5, "currencyEUR", 0, w=3, color_="orange"),
    stat("Year forecast", 'shelly_forecast_cost_eur{period="year"}', 21, 5, "currencyEUR", 0, w=3, color_="red",
         desc="Expected total for this calendar year at the average daily cost so far + full base fee"),
]
y = 9
panels += [
    row("Live", y),
    timeseries("Power", [('shelly_power_watts{phase="total"}', "total"), ('shelly_power_watts{phase=~"a|b|c"}', "L{{phase}}")], 0, y + 1, 24, 8, "watt",
               overrides=[color("total", "green")]),
    timeseries("Energy per hour (today + yesterday)", [('sum by (tariff) (increase(shelly_energy_kwh{period="total"}[1h] offset -1h))', "{{tariff}}")],
               0, y + 9, 12, 8, "kwatth", bars=True, stack=True, interval="1h", time_from="now-1d/d", decimals=2,
               overrides=[color("ht", HT), color("nt", NT)], desc="Each bar = the clock hour starting at its timestamp"),
    timeseries("Power per phase (avg per hour)", [('avg_over_time(shelly_power_watts{phase=~"a|b|c"}[1h])', "L{{phase}}")],
               12, y + 9, 12, 8, "watt", interval="1h"),
]
y = 27
panels += [
    row("Daily", y),
    bars("Energy per day (last 31 days)", "day", "energy", 0, y + 1, 12, 9, n_desc=31),
    bars("Cost per day (last 31 days, incl. base fee)", "day", "cost", 12, y + 1, 12, 9, n_desc=31),
]
y = 37
panels += [
    row("Weekly", y),
    bars("Energy per week", "week", "energy", 0, y + 1, 12, 8, n_desc=13),
    bars("Cost per week", "week", "cost", 12, y + 1, 12, 8, n_desc=13),
]
y = 46
panels += [
    row("Monthly & yearly", y),
    bars("Energy per month", "month", "energy", 0, y + 1, 12, 8, n_desc=13),
    bars("Cost per month", "month", "cost", 12, y + 1, 12, 8, n_desc=13),
    table("Months", "month", 0, y + 9, 24, 8, "Month"),
    table("Years", "year", 0, y + 17, 24, 4, "Year"),
]
y = 68
panels += [
    row("Grid", y),
    timeseries("Voltage", [("shelly_voltage_volts", "L{{phase}}")], 0, y + 1, 12, 7, "volt", decimals=1),
    timeseries("Current", [('shelly_current_amps{phase=~"a|b|c"}', "L{{phase}}")], 12, y + 1, 12, 7, "amp", decimals=2),
]

dash = {"uid": "shelly-energy", "title": "Strom / Shelly Pro 3EM", "tags": ["energy"], "timezone": "browser",
        "schemaVersion": 39, "version": 2, "refresh": "1m", "time": {"from": "now-7d", "to": "now"}, "panels": panels}
with open(os.path.join(ROOT, "grafana", "dashboards", "energy.json"), "w", newline="\n") as f:
    json.dump(dash, f, indent=1, ensure_ascii=False)
print("wrote", len(panels), "panels")
