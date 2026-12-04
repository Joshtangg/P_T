"""Simulated IoT sensors for CampusNav. Run:  python simulator.py  to make crowd_history.csv"""
import json
import random
from datetime import datetime
import numpy as np
import pandas as pd

CAMPUS_FILE = "campus.geojson"

# Every building becomes a "zone" with a fake people counter
ZONES = []
_CAP = {}        # building NAME (upper case) -> capacity typed by the admin when the building was added


def refresh_zones(path=CAMPUS_FILE):
    """(Re)read the buildings from the map file. ZONES is updated IN PLACE, so every module that imported it
    sees a building the admin just added, without restarting the server."""
    global _CAP
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    zones, caps = [], {}
    for ft in data["features"]:
        p = ft["properties"]
        if p.get("kind") == "building" and p.get("name"):
            name = p["name"].strip()
            zones.append({"id": p["id"], "name": name})
            c = p.get("capacity")
            if isinstance(c, int) and not isinstance(c, bool) and c > 0:
                caps[name.upper()] = c
    _CAP = caps
    ZONES[:] = zones


refresh_zones()


def capacity_of(name):
    n = name.upper()
    if n.strip() in _CAP:
        return _CAP[n.strip()]
    if "CAFETERIA" in n: return 200
    if "ACADEMIC" in n: return 300
    if "LIRC" in n or "LEARNING" in n: return 150
    if "ADMIN" in n: return 100
    if "IC BUILDING" in n: return 120
    if "CLINIC" in n: return 30
    if "GUARD" in n: return 20
    if "COTTAGE" in n: return 15
    return 80


def base_ratio(name, day, hour):
    """How full a place usually is (0 to 1). day: 0=Mon ... 6=Sun"""
    n = name.upper()
    if day >= 5:
        return 0.03
    if hour < 7 or hour > 17:
        return 0.02
    if "CAFETERIA" in n:
        if 11 <= hour <= 13: return 0.85
        if hour in (7, 8): return 0.30
        return 0.15
    if "GUARD" in n:
        if hour in (7, 8): return 0.80
        if hour in (16, 17): return 0.70
        return 0.20
    if hour == 12: return 0.25
    if 8 <= hour <= 11 or 13 <= hour <= 16: return 0.60
    return 0.15


def level_from_ratio(r):
    if r < 0.40: return "low"
    if r < 0.75: return "medium"
    return "high"


def _factor(zone):
    factor = 0.7 + (int(zone["id"][1:]) % 4) * 0.1   # each place is a bit different
    if any(k in zone["name"].upper() for k in ("CAFETERIA", "GUARD")):
        factor = 1.0   # keep the busy spots clearly busy
    return factor


def expected_ratio(zone, day, hour):
    """The usual (noise-free) crowd for a place. The AI uses this for a building that has no training data yet."""
    return max(0.0, min(1.1, base_ratio(zone["name"], day, hour) * _factor(zone)))


def one_count(zone, day, hour):
    cap = capacity_of(zone["name"])
    ratio = base_ratio(zone["name"], day, hour) * _factor(zone) + random.uniform(-0.08, 0.08)
    ratio = max(0.0, min(1.1, ratio))
    return int(ratio * cap), cap, ratio


def make_history():
    rows = []
    for week in range(4):
        for day in range(7):
            for hour in range(6, 20):
                for z in ZONES:
                    count, cap, ratio = one_count(z, day, hour)
                    rows.append([z["id"], z["name"], day, hour, count, cap, round(ratio, 3)])
    df = pd.DataFrame(rows, columns=["zone_id", "zone_name", "day", "hour", "count", "capacity", "ratio"])
    df.to_csv("crowd_history.csv", index=False)
    print("Saved crowd_history.csv with", len(df), "rows")


def live_counts(day=None, hour=None):
    """Fake 'live sensor' numbers. Pass day/hour to demo a busy time."""
    now = datetime.now()
    day = now.weekday() if day is None else day
    hour = now.hour if hour is None else hour
    out = []
    for z in ZONES:
        count, cap, ratio = one_count(z, day, hour)
        out.append({"id": z["id"], "name": z["name"], "count": count,
                    "capacity": cap, "ratio": round(ratio, 2),
                    "level": level_from_ratio(ratio)})
    return out




# ---------------------------------------------------------------- time series (for the 15-minute forecast)
STEP_MIN = 5        # one reading every 5 minutes
SERIES_FILE = "crowd_series.csv"


def make_series(days=14, seed=11):
    """Simulated 5-minute crowd readings for `days` days. Besides the normal daily pattern, weekday surges are added
    (a place suddenly fills up over ~20 minutes, stays busy, then empties), so the model has something to learn
    that the hour-of-day average can not predict. Saved to crowd_series.csv."""
    rng = np.random.default_rng(seed)
    mins = np.arange(6 * 60, 20 * 60, STEP_MIN)
    n = len(mins)
    frames = []
    for z in ZONES:
        zn = int(z["id"][1:])
        factor = 0.7 + (zn % 4) * 0.1
        if any(k in z["name"].upper() for k in ("CAFETERIA", "GUARD")):
            factor = 1.0
        for d in range(days):
            dow = d % 7
            hb = np.array([base_ratio(z["name"], dow, h) * factor for h in range(6, 20)])
            base = np.interp(mins / 60.0, np.arange(6, 20) + 0.5, hb)
            noise = np.zeros(n)
            for i in range(1, n):
                noise[i] = 0.8 * noise[i - 1] + rng.normal(0, 0.03)
            surge = np.zeros(n)
            if dow < 5 and rng.random() < 0.4:
                start = int(rng.integers(24, 132))                 # between 8:00 and 17:00
                amp = rng.uniform(0.35, 0.6)
                hold = int(rng.integers(4, 9))
                shape = np.concatenate([np.linspace(0, 1, 5)[1:], np.ones(hold), np.linspace(1, 0, 4)[1:]]) * amp
                end = min(n, start + len(shape))
                surge[start:end] = shape[:end - start]
            ratio = np.clip(base + noise + surge, 0, 1.1)
            frames.append(pd.DataFrame({"zone_id": z["id"], "dayidx": d, "dow": dow,
                                        "hour": mins // 60, "minute": mins % 60, "ratio": np.round(ratio, 3)}))
    df = pd.concat(frames, ignore_index=True)
    df.to_csv(SERIES_FILE, index=False)
    print("Saved", SERIES_FILE, "with", len(df), "rows")
    return df


if __name__ == "__main__":
    make_history()
    make_series()