import json, os
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DS = {"type": "prometheus", "uid": "prometheus"}
pid = [0]
def nid():
    pid[0] += 1
    return pid[0]

def stat(title, expr, x, unit, decimals=None, w=4, mappings=None, color="blue"):
    p = {"id": nid(), "type": "stat", "title": title, "datasource": DS,
         "gridPos": {"x": x, "y": 0, "w": w, "h": 4},
         "targets": [{"datasource": DS, "expr": expr, "refId": "A", "instant": True}],
         "options": {"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "value", "graphMode": "none"},
         "fieldConfig": {"defaults": {"unit": unit, "color": {"mode": "fixed", "fixedColor": color},
                                      "mappings": mappings or []}, "overrides": []}}
    if decimals is not None:
        p["fieldConfig"]["defaults"]["decimals"] = decimals
    return p

def ts(title, targets, y, w, h, unit, kind="timeseries", stack=False, x=0, interval=None):
    p = {"id": nid(), "type": kind, "title": title, "datasource": DS,
         "gridPos": {"x": x, "y": y, "w": w, "h": h},
         "targets": [{"datasource": DS, "expr": e, "legendFormat": l, "refId": chr(65 + i)} for i, (e, l) in enumerate(targets)],
         "fieldConfig": {"defaults": {"unit": unit, "custom": {"fillOpacity": 25 if kind == "timeseries" else 80,
                                                                  "stacking": {"mode": "normal" if stack else "none"},
                                                                  "drawStyle": "bars" if kind == "barchart" else "line"}}, "overrides": []},
         "options": {"legend": {"displayMode": "list", "placement": "bottom"}}}
    if interval:
        p["interval"] = interval
    return p

nt_map = [{"type": "value", "options": {"0": {"text": "HT (day)", "color": "orange"}, "1": {"text": "NT (night)", "color": "blue"}}}]
panels = [
    stat("Power now", 'shelly_power_watts{phase="total"}', 0, "watt", 0, color="green"),
    stat("Tariff now", "shelly_tariff_nt", 4, "none", mappings=nt_map),
    stat("Today kWh", 'sum(shelly_energy_kwh{period="today"})', 8, "kwatth", 2),
    stat("Today cost", 'shelly_cost_eur{period="today",component="total"}', 12, "currencyEUR", 2, color="orange"),
    stat("Month kWh", 'sum(shelly_energy_kwh{period="month"})', 16, "kwatth", 1),
    stat("Month cost", 'shelly_cost_eur{period="month",component="total"}', 20, "currencyEUR", 2, color="orange"),
    ts("Power", [('shelly_power_watts{phase="total"}', "total"), ('shelly_power_watts{phase=~"a|b|c"}', "L{{phase}}")], 4, 24, 8, "watt"),
    ts("Energy per hour (HT / NT)", [('sum by (tariff) (increase(shelly_energy_kwh{period="total"}[1h]))', "{{tariff}}")], 12, 12, 8, "kwatth", "barchart", True, 0, "1h"),
    ts("Cost per day (incl. base fee)", [('increase(shelly_cost_eur{period="total",component="total"}[1d])', "EUR/day")], 12, 12, 8, "currencyEUR", "barchart", False, 12, "1d"),
    ts("Energy per day (HT / NT)", [('sum by (tariff) (increase(shelly_energy_kwh{period="total"}[1d]))', "{{tariff}}")], 20, 12, 8, "kwatth", "barchart", True, 0, "1d"),
    ts("Voltage", [("shelly_voltage_volts", "L{{phase}}")], 20, 12, 8, "volt", x=12),
]
dash = {"uid": "shelly-energy", "title": "Strom / Shelly Pro 3EM", "tags": ["energy"], "timezone": "browser",
        "schemaVersion": 39, "version": 1, "refresh": "30s", "time": {"from": "now-7d", "to": "now"}, "panels": panels}
json.dump(dash, open(os.path.join(ROOT, "grafana", "dashboards", "energy.json"), "w"), indent=1)
