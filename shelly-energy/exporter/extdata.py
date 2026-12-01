"""Hourly external data for the exporter, cached in a JSON file next to the ledger.

* day-ahead wholesale price, bidding zone DE-LU   (Energy-Charts / Fraunhofer ISE, data: Bundesnetzagentur | SMARD.de, CC BY 4.0)
* grid CO2 intensity of German electricity in g/kWh, actual + forecast for the rest of today   (Energy-Charts)
* outdoor temperature at your location   (Open-Meteo, CC BY 4.0)

All values are stored per UTC hour (epoch seconds of the hour start); 15-minute values are averaged per hour.
Only public data is requested; the coordinates (default: Fuerth city centre) are the only thing sent.
"""
import json
import logging
import math
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone

import requests

log = logging.getLogger("shelly-energy")
H = 3600
EC = "https://api.energy-charts.info"
UA = {"User-Agent": "shelly-energy-exporter"}


def hourly(ts_list, vals):
    """15-min (or hourly) series -> {hour_epoch: mean}, None values ignored."""
    acc = {}
    for t, v in zip(ts_list, vals):
        if v is None:
            continue
        h = int(t) // H * H
        s = acc.setdefault(h, [0.0, 0])
        s[0] += v
        s[1] += 1
    return {h: s[0] / s[1] for h, s in acc.items()}


class ExtData:
    KINDS = ("price", "co2", "temp")

    def __init__(self, path, lat, lon, bzn="DE-LU", country="de", tz=None):
        self.path, self.lat, self.lon, self.bzn, self.country, self.tz = path, lat, lon, bzn, country, tz
        self.lock = threading.Lock()
        self.d = {k: {} for k in self.KINDS}     # price EUR/MWh, co2 g/kWh, temp degC
        self.co2_fc = {}                          # forecast, only for hours >= now
        self.last_ok = {k: 0 for k in self.KINDS}
        self.load()

    # ------------------------------------------------------------------ persistence
    def load(self):
        try:
            with open(self.path) as f:
                raw = json.load(f)
            self.d = {k: {int(h): v for h, v in raw.get(k, {}).items()} for k in self.KINDS}
            log.info("External data cache: %s", {k: len(v) for k, v in self.d.items()})
        except FileNotFoundError:
            pass
        except Exception as e:
            log.error("External data cache unreadable (%s), starting empty", e)

    def save(self):
        with self.lock:
            data = json.dumps({k: {str(h): round(v, 3) for h, v in self.d[k].items()} for k in self.KINDS})
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            f.write(data)
        os.replace(tmp, self.path)

    # ------------------------------------------------------------------ lookups
    def get(self, kind, h):
        return self.d[kind].get(h)

    def co2_at(self, h):
        """Actual intensity, else forecast, else (actuals lag a few hours) the newest actual of the 6 hours before."""
        v = self.d["co2"].get(h)
        if v is None:
            v = self.co2_fc.get(h)
        if v is None and h >= time.time() - 8 * H:
            v = next((self.d["co2"][x] for x in range(h - H, h - 7 * H, -H) if x in self.d["co2"]), None)
        return v

    def now(self, ts=None):
        cur = int((ts or time.time()) // H * H)
        return {"price": self.d["price"].get(cur), "co2": self.co2_at(cur), "temp": self.d["temp"].get(cur)}

    def ahead(self, hours=36, ts=None):
        """[(hour_epoch, price EUR/MWh or None, co2 forecast or None)] from the current hour on, while data exists."""
        cur = int((ts or time.time()) // H * H)
        out = []
        for i in range(hours):
            h = cur + i * H
            p, c = self.d["price"].get(h), self.co2_at(h)
            if p is None and c is None:
                break
            out.append((h, p, c))
        return out

    # ------------------------------------------------------------------ fetching
    def _get(self, url, params):
        r = requests.get(url, params=params, headers=UA, timeout=60)
        r.raise_for_status()
        return r.json()

    def _merge(self, kind, values, keep_existing_before=None):
        with self.lock:
            for h, v in values.items():
                if keep_existing_before is not None and h < keep_existing_before and h in self.d[kind]:
                    continue
                self.d[kind][h] = v

    def _missing_days(self, kind, first_h, last_h):
        """Local dates between first_h and last_h with fewer than 23 hourly values (DST days have 23/25)."""
        out, d = [], datetime.fromtimestamp(first_h, self.tz).date()
        end = datetime.fromtimestamp(last_h, self.tz).date()
        while d <= end:
            t0 = int(datetime(d.year, d.month, d.day, tzinfo=self.tz).timestamp())
            n = sum(1 for h in range(t0, t0 + 24 * H, H) if h in self.d[kind] and h <= last_h)
            need = min(23, (last_h - t0) // H + 1)
            if n < need:
                out.append(d)
            d += timedelta(days=1)
        return out

    @staticmethod
    def _ranges(days, max_len=30):
        """[date, ...] -> [(start, end)] contiguous chunks of at most max_len days."""
        out = []
        for d in days:
            if out and (d - out[-1][1]).days == 1 and (d - out[-1][0]).days < max_len:
                out[-1][1] = d
            else:
                out.append([d, d])
        return [(a, b) for a, b in out]

    def fetch_ec(self, kind, start, end):
        if kind == "price":
            j = self._get(f"{EC}/price", {"bzn": self.bzn, "start": start.isoformat(), "end": end.isoformat()})
            self._merge("price", hourly(j["unix_seconds"], j["price"]))
        else:
            j = self._get(f"{EC}/co2eq", {"country": self.country, "start": start.isoformat(), "end": end.isoformat()})
            self._merge("co2", hourly(j["unix_seconds"], j["co2eq"]))
            cur = int(time.time() // H * H)
            fc = {h: v for h, v in hourly(j["unix_seconds"], j.get("co2eq_forecast") or []).items() if h >= cur}
            with self.lock:
                self.co2_fc = {h: v for h, v in {**self.co2_fc, **fc}.items() if h >= cur}

    def fetch_temp(self, first_h):
        now = time.time()
        days_back = math.ceil((now - first_h) / 86400) + 1
        if days_back > 90:          # older history: archive API (lags ~5 days behind)
            a = datetime.fromtimestamp(first_h, timezone.utc).date()
            b = date.today() - timedelta(days=80)
            j = self._get("https://archive-api.open-meteo.com/v1/archive",
                          {"latitude": self.lat, "longitude": self.lon, "start_date": a.isoformat(), "end_date": b.isoformat(),
                           "hourly": "temperature_2m", "timezone": "UTC", "timeformat": "unixtime"})
            self._merge("temp", hourly(j["hourly"]["time"], j["hourly"]["temperature_2m"]))
        j = self._get("https://api.open-meteo.com/v1/forecast",
                      {"latitude": self.lat, "longitude": self.lon, "hourly": "temperature_2m", "past_days": min(days_back, 92),
                       "forecast_days": 2, "timezone": "UTC", "timeformat": "unixtime"})
        self._merge("temp", hourly(j["hourly"]["time"], j["hourly"]["temperature_2m"]))

    def refresh(self, first_h):
        """Fill gaps since first_h and refresh the recent past + the coming day. Errors are logged, never raised."""
        now = time.time()
        cur = int(now // H * H)
        today = datetime.fromtimestamp(now, self.tz).date()
        for kind in ("price", "co2"):
            try:
                gaps = self._missing_days(kind, first_h, cur - (4 * H if kind == "co2" else 0))
                recent = [today - timedelta(days=2), today - timedelta(days=1), today] + ([today + timedelta(days=1)] if kind == "price" else [])
                for a, b in self._ranges(sorted(set(gaps) | set(recent))):
                    self.fetch_ec(kind, a, b)
                self.last_ok[kind] = now
            except Exception as e:
                log.warning("Fetching %s failed: %s", kind, e)
        try:
            if self._missing_days("temp", first_h, cur) or now - self.last_ok["temp"] > 3000:
                self.fetch_temp(first_h if self._missing_days("temp", first_h, cur) else now - 2 * 86400)
            self.last_ok["temp"] = now
        except Exception as e:
            log.warning("Fetching temperature failed: %s", e)
        try:
            self.save()
        except Exception as e:
            log.error("Saving external data failed: %s", e)
