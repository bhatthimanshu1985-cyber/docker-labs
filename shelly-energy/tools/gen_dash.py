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
         e('tariff="nt"') + " / " + e('tariff=~"ht|nt"'),
         f'sum by (label) (shelly_calendar_dyn_cost_eur{{bucket="{bucket}"}})',
         f'sum by (label) (shelly_calendar_co2_kg{{bucket="{bucket}"}})',
         f'sum by (label) (shelly_calendar_temp_celsius{{bucket="{bucket}"}})']
    names = {"label": first_col, "Value #A": "HT kWh", "Value #B": "NT kWh", "Value #C": "Total kWh", "Value #D": "HT €",
             "Value #E": "NT €", "Value #F": "Base fee €", "Value #G": "Total €", "Value #H": "Avg €/kWh", "Value #I": "NT share",
             "Value #J": "Dynamic €", "Value #K": "CO₂", "Value #L": "Avg °C"}
    targets, transforms = merged(q, sort_desc=True, rename=names, hide=("Time", "Value #D", "Value #E"))   # HT €/NT € hidden to fit
    unit = lambda col, u, d: {"matcher": {"id": "byName", "options": col}, "properties": [{"id": "unit", "value": u}, {"id": "decimals", "value": d}]}
    ov = [unit(c, "kwatth", 1) for c in ("HT kWh", "NT kWh", "Total kWh")] + \
         [unit(c, "currencyEUR", 2) for c in ("HT €", "NT €", "Base fee €", "Total €")] + \
         [unit("Avg €/kWh", "currencyEUR", 4), unit("NT share", "percentunit", 0),
          unit("Dynamic €", "currencyEUR", 2), unit("CO₂", "masskg", 1), unit("Avg °C", "celsius", 1),
          {"matcher": {"id": "byName", "options": "Total €"},
           "properties": [{"id": "custom.cellOptions", "value": {"type": "color-text"}}, {"id": "color", "value": {"mode": "fixed", "fixedColor": "orange"}}]},
          {"matcher": {"id": "byName", "options": "Total kWh"},
           "properties": [{"id": "custom.cellOptions", "value": {"type": "color-text"}}, {"id": "color", "value": {"mode": "fixed", "fixedColor": "blue"}}]}]
    return {"id": nid(), "type": "table", "title": title, "datasource": DS, "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "targets": targets, "transformations": transforms,
            "fieldConfig": {"defaults": {"custom": {"align": "right", "minWidth": 70}}, "overrides": ov},
            "options": {"showHeader": True, "cellHeight": "sm", "footer": {"show": False}}}


def named_stat(title, expr, x, y, unit, decimals, color_):
    """Stat that shows the value and the 'slot' label (e.g. which hour) underneath."""
    p = stat(title, expr, x, y, unit, decimals, color_=color_)
    p["options"]["textMode"] = "value_and_name"
    p["fieldConfig"]["defaults"]["displayName"] = "${__field.labels.slot}"
    return p


def delta_stat(title, period, x, y):
    expr = (f'sum(shelly_dyn_cost_eur{{period="{period}"}}) - '
            f'sum(shelly_cost_eur{{period="{period}",component="total"}})')
    p = stat(title, expr, x, y, "currencyEUR", 2,
             desc="Positive (green) = your fixed HT/NT tariff was cheaper by this amount; negative (red) = dynamic would have saved money")
    p["fieldConfig"]["defaults"]["color"] = {"mode": "thresholds"}
    p["fieldConfig"]["defaults"]["thresholds"] = {"mode": "absolute", "steps": [{"color": "red", "value": None}, {"color": "green", "value": 0}]}
    return p


def multi_bars(title, bucket, series, unit, x, y, w, h, n=31, stack=False, right_axis=None):
    """Calendar bars from several instant queries [(expr, name, color)], joined on the calendar label."""
    q = [short(e, bucket) for e, _, _ in series]
    names = {f"Value #{chr(65 + i)}": nm for i, (_, nm, _) in enumerate(series)}
    if len(series) == 1:
        names["Value"] = series[0][1]    # a single query is not suffixed with #A
    targets, transforms = merged(q, rename=names)
    transforms = [transforms[0], {"id": "sortBy", "options": {"sort": [{"field": "label", "desc": True}]}},
                  {"id": "limit", "options": {"limitField": n}},
                  {"id": "sortBy", "options": {"sort": [{"field": "label", "desc": False}]}}, transforms[2]]
    ov = [color(nm, c) for _, nm, c in series]
    for nm, u in (right_axis or {}).items():
        ov.append({"matcher": {"id": "byName", "options": nm},
                   "properties": [{"id": "unit", "value": u}, {"id": "custom.axisPlacement", "value": "right"}, {"id": "decimals", "value": 1}]})
    return {"id": nid(), "type": "barchart", "title": title, "datasource": DS, "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "targets": targets, "transformations": transforms,
            "fieldConfig": {"defaults": {"unit": unit, "decimals": 2, "custom": {"fillOpacity": 85, "lineWidth": 0}}, "overrides": ov},
            "options": {"xField": "x", "stacking": "normal" if stack else "none", "showValue": "never", "barWidth": 0.85,
                        "groupWidth": 0.75, "xTickLabelRotation": -45 if bucket == "day" else 0, "xTickLabelSpacing": 0,
                        "legend": {"displayMode": "list", "placement": "bottom", "calcs": [] if right_axis else ["sum"]},
                        "tooltip": {"mode": "multi", "sort": "none"}}}


def ahead_bars(title, metric, unit, x, y, w, h, steps, decimals):
    """Bars per coming hour (labels slot='YYYY-MM-DD HH:00', x='DD. HH h'), coloured relative to min/max of the shown hours."""
    targets = [{"datasource": DS, "expr": metric, "refId": "A", "instant": True, "range": False, "format": "table"}]
    transforms = [{"id": "sortBy", "options": {"sort": [{"field": "slot"}]}},
                  {"id": "organize", "options": {"excludeByName": {"Time": True, "slot": True, "__name__": True, "instance": True, "job": True},
                                                 "renameByName": {"Value": "price"}}}]
    return {"id": nid(), "type": "barchart", "title": title, "datasource": DS, "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "targets": targets, "transformations": transforms,
            "fieldConfig": {"defaults": {"unit": unit, "decimals": decimals, "color": {"mode": "thresholds"},
                                         "thresholds": {"mode": "percentage", "steps": [{"color": c, "value": v} for v, c in steps]},
                                         "custom": {"fillOpacity": 85, "lineWidth": 0}}, "overrides": []},
            "options": {"xField": "x", "colorByField": "price", "showValue": "never", "barWidth": 0.9, "xTickLabelRotation": -45,
                        "xTickLabelSpacing": 0, "legend": {"showLegend": False}, "tooltip": {"mode": "single"}}}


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
    stat("Month so far", C("month"), 12, 5, "currencyEUR", 2, w=3, color_="orange"),
    stat("Month forecast", 'shelly_forecast_cost_eur{period="month"}', 15, 5, "currencyEUR", 0, w=3, color_="red",
         desc="Expected total for this month: energy cost so far extrapolated to the full month + full monthly base fee"),
    stat("Since start", C("year"), 18, 5, "currencyEUR", 0, w=3, color_="orange"),
    stat("12M forecast", 'shelly_forecast_cost_eur{period="year"}', 21, 5, "prefix:€", 0, w=3, color_="red",
         desc="12-month projection at the average daily energy cost since tracking started x 365, plus the full annual base fee"),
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
    row("Dynamic tariff check (estimate)", y),
    stat("Spot price now", "shelly_spot_price_eur_per_kwh", 0, y + 1, "currencyEUR", 4, color_="purple",
         desc="Day-ahead wholesale price DE-LU for the current hour, net (Energy-Charts / SMARD)"),
    stat("Dynamic price now", "shelly_dyn_price_eur_per_kwh", 4, y + 1, "currencyEUR", 4, color_="purple",
         desc="Spot price + VAT + DYN_SURCHARGE_CT (grid fee, levies, tax, supplier margin) - set your real offer in .env"),
    named_stat("Cheapest hour (next 36 h)", "shelly_cheapest_hour_dyn_price_eur_per_kwh", 8, y + 1, "currencyEUR", 4, "green"),
    stat("Month on dynamic", 'shelly_dyn_cost_eur{period="month"}', 12, y + 1, "currencyEUR", 2, color_="purple",
         desc="What this month would have cost on a dynamic tariff with your hourly usage (energy + base fee)"),
    delta_stat("Month: dynamic minus yours", "month", 16, y + 1),
    delta_stat("Last month: dynamic minus yours", "last_month", 20, y + 1),
    multi_bars("Your tariff vs dynamic tariff per month", "month",
               [('sum by (label) (shelly_calendar_cost_eur{bucket="month",component="total"})', "Your tariff", HT),
                ('sum by (label) (shelly_calendar_dyn_cost_eur{bucket="month"})', "Dynamic (estimate)", "purple")],
               "currencyEUR", 0, y + 5, 12, 8, n=13, stack=False),
    multi_bars("Your tariff vs dynamic tariff per day (last 31 days)", "day",
               [('sum by (label) (shelly_calendar_cost_eur{bucket="day",component="total"})', "Your tariff", HT),
                ('sum by (label) (shelly_calendar_dyn_cost_eur{bucket="day"})', "Dynamic (estimate)", "purple")],
               "currencyEUR", 12, y + 5, 12, 8, n=31, stack=False),
    ahead_bars("Dynamic price for the coming hours (estimate)", "shelly_ahead_dyn_price_eur_per_kwh", "currencyEUR", 0, y + 13, 24, 7,
               [(None, "green"), (34, "#EAB839"), (67, "red")], 3),
]
y = 89
panels += [
    row("CO₂", y),
    stat("Grid CO₂ now", "shelly_grid_co2_g_per_kwh", 0, y + 1, "none", 0, color_="purple",
         desc="g CO₂ per kWh of German grid electricity (Energy-Charts); actual values lag a few hours, then the forecast is used"),
    named_stat("Greenest hour today", "shelly_greenest_hour_co2_g_per_kwh", 4, y + 1, "none", 0, "green"),
    stat("Today CO₂", 'shelly_co2_kg{period="today"}', 8, y + 1, "masskg", 2, color_="#8e8e8e"),
    stat("Month CO₂", 'shelly_co2_kg{period="month"}', 12, y + 1, "masskg", 1, color_="#8e8e8e"),
    stat("Year CO₂", 'shelly_co2_kg{period="year"}', 16, y + 1, "masskg", 0, color_="#8e8e8e"),
    stat("Your avg g CO₂/kWh (month)", 'sum(shelly_co2_kg{period="month"}) / sum(shelly_energy_kwh{period="month"}) * 1000', 20, y + 1, "none", 0,
         color_="#8e8e8e", desc="Usage-weighted grid intensity: lower than the grid average means you use power in greener hours"),
    multi_bars("CO₂ per day (last 31 days)", "day", [('sum by (label) (shelly_calendar_co2_kg{bucket="day"})', "CO₂", "#8e8e8e")],
               "masskg", 0, y + 5, 12, 8, n=31),
    multi_bars("CO₂ per month", "month", [('sum by (label) (shelly_calendar_co2_kg{bucket="month"})', "CO₂", "#8e8e8e")],
               "masskg", 12, y + 5, 12, 8, n=13),
]
y = 103
panels += [
    row("Weather", y),
    stat("Outdoor now", "shelly_outdoor_temperature_celsius", 0, y + 1, "celsius", 1, color_="text"),
    stat("Today avg", 'shelly_outdoor_temperature_avg_celsius{period="today"}', 0, y + 5, "celsius", 1, color_="text"),
    stat("Month avg", 'shelly_outdoor_temperature_avg_celsius{period="month"}', 0, y + 9, "celsius", 1, color_="text"),
    multi_bars("Energy and outdoor temperature per day (last 31 days)", "day",
               [('sum by (label) (shelly_calendar_energy_kwh{bucket="day"})', "kWh", "blue"),
                ('sum by (label) (shelly_calendar_temp_celsius{bucket="day"})', "°C", "#FF9830")],
               "kwatth", 4, y + 1, 20, 12, n=31, stack=False, right_axis={"°C": "celsius"}),
]
y = 117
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
