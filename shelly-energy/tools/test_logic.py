import os, sys
os.environ.update(PRICE_HT_CT="40", PRICE_NT_CT="30", BASE_FEE_EUR_YEAR="365", STATE_FILE="/tmp/t_state.json", HOLIDAY_EXCLUDE="08-15")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "exporter"))
import app
from datetime import datetime
def ts(s): return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=app.TZ).timestamp()
cases = {  # 2026-11-30 is a Monday
 "2026-11-30 05:59": True, "2026-11-30 06:00": False, "2026-11-30 21:59": False, "2026-11-30 22:00": True,
 "2026-12-05 12:59": False, "2026-12-05 13:00": True,   # Saturday
 "2026-12-06 12:00": True, "2026-12-07 05:00": True, "2026-12-07 06:00": False,  # Sunday, then Monday
 "2026-12-25 12:00": True,   # Christmas (Friday) all day NT
 "2026-12-24 12:00": False,  # Dec 24 is no legal holiday
 "2026-08-15 12:00": False,  # Saturday? (excluded holiday) -> 2026-08-15 is Saturday before 13:00
 "2027-01-01 12:00": True, "2026-12-26 10:00": True,
}
bad = [(k, v, app.is_nt(ts(k))) for k, v in cases.items() if app.is_nt(ts(k)) != v]
print("tariff cases:", len(cases), "failures:", bad)
# DST: 2026-10-25 03:00 -> clocks go back; Sunday anyway; check a weekday around switch
print("2026-10-26 (Mon) 12:00 HT:", not app.is_nt(ts("2026-10-26 12:00")))
# accrue: 10 kWh from Mon 20:00 to Mon 24:00 (2h HT, 2h NT) -> 5 HT, 5 NT
app.STATE.update(last_wh=None, last_ts=None, start_date="2026-11-30", days={})
app.accrue(ts("2026-11-30 20:00"), ts("2026-12-01 00:00"), 10.0)
d = app.STATE["days"]["2026-11-30"]
print("accrue split:", {k: round(v, 4) for k, v in d.items()})
assert abs(d["ht_kwh"] - 5) < 1e-9 and abs(d["nt_kwh"] - 5) < 1e-9
assert abs(d["cost_ht"] - 2.0) < 1e-9 and abs(d["cost_nt"] - 1.5) < 1e-9
# multi-day gap crossing midnight: 24 kWh over Mon 12:00 -> Tue 12:00 = 12h each side of midnight
app.STATE["days"] = {}
app.accrue(ts("2026-11-30 12:00"), ts("2026-12-01 12:00"), 24.0)
print({k: {a: round(b, 3) for a, b in v.items()} for k, v in app.STATE["days"].items()})
# base fee: 365/yr -> 1 EUR/day, check period_sum for a full past day
from datetime import date
s = app.period_sum(date(2026, 11, 30), date(2026, 11, 30), date(2026, 12, 1), 0.5)
print("base fee full day:", round(s["base"], 4), "(expect 1.0)")
print("ALL OK" if not bad else "FAILED")
