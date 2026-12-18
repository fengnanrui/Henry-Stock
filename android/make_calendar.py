"""Bake dated exchange sessions into the device build. Run from project root."""

import json
from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from feeds import calendar
import pandas as pd

data = {}
for k, exchange in [("CN", "XSHG"), ("HK", "XHKG"), ("US", "XNYS")]:
    c = calendar(k)
    dates = {}
    for dt, r in c.schedule.loc["2025":"2028"].iterrows():
        dates[str(dt.date())] = [int(t.timestamp()) if pd.notna(t) else 0 for t in r]
    data[k] = dates
    print(k, len(dates), list(dates)[-1])
Path("android/src/main/assets/sessions.json").write_text(
    json.dumps(data, separators=(",", ":"))
)
