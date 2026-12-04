"""Keeps the readings sent by the sensor nodes (the IoT data).

Two jobs:
  1. LIVE      - the newest reading of every building, used for the map colors and for routing.
  2. sensor_log.csv - a saved copy of the readings. The AI model re-trains on this file.
"""
import csv
import os
import threading
import time
from collections import deque
from datetime import datetime

LOG = "sensor_log.csv"
FRESH_SECONDS = 30        # a reading older than this counts as "sensor offline"
LOG_EVERY_SECONDS = 30    # save at most one reading per building every 30 s (keeps the file small)

HISTORY = {}              # building id -> recent (time, ratio) pairs, used for the 15-minute forecast
HISTORY_KEEP_SECONDS = 3600
HISTORY_EVERY_SECONDS = 2
LIVE = {}                 # building id -> {"count", "ratio", "time", "sensor"}
new_rows_since_train = 0  # how many new rows were saved since the model was last trained
_last_logged = {}
_lock = threading.Lock()


def _ensure_log():
    if not os.path.exists(LOG):
        with open(LOG, "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(["timestamp", "day", "hour", "zone_id", "zone_name", "count", "capacity", "ratio"])


def record(zone_id, zone_name, count, capacity, sensor="", day=None, hour=None, save=True):
    """Store one reading. Returns the ratio (people / capacity)."""
    global new_rows_since_train
    ratio = min(1.1, max(0.0, count / capacity))
    now = time.time()
    with _lock:
        LIVE[zone_id] = {"count": count, "ratio": ratio, "time": now, "sensor": sensor}
        h = HISTORY.setdefault(zone_id, deque())
        if not h or now - h[-1][0] >= HISTORY_EVERY_SECONDS:
            h.append((now, ratio))
        while h and now - h[0][0] > HISTORY_KEEP_SECONDS:
            h.popleft()
        if save and now - _last_logged.get(zone_id, 0) >= LOG_EVERY_SECONDS:
            _ensure_log()
            d = datetime.now()
            with open(LOG, "a", newline="", encoding="utf-8") as f:
                csv.writer(f).writerow([d.isoformat(timespec="seconds"),
                                        d.weekday() if day is None else int(day),
                                        d.hour if hour is None else int(hour),
                                        zone_id, zone_name, count, capacity, round(ratio, 3)])
            _last_logged[zone_id] = now
            new_rows_since_train += 1
    return ratio


def fresh():
    """Readings that arrived in the last FRESH_SECONDS seconds."""
    now = time.time()
    with _lock:
        return {z: dict(r) for z, r in LIVE.items() if now - r["time"] <= FRESH_SECONDS}


def reset_counter():
    global new_rows_since_train
    new_rows_since_train = 0


def log_rows():
    """Number of saved sensor rows."""
    if not os.path.exists(LOG):
        return 0
    with open(LOG, encoding="utf-8") as f:
        return max(0, sum(1 for _ in f) - 1)


def recent_ratios(time_scale=1.0, need_minutes=15):
    """For every building with enough history: (ratio now, ratio 5 minutes ago, ratio 15 minutes ago).
    time_scale > 1 makes the clock run faster for demos (30 = one real second counts as 30 seconds).
    A building whose history is shorter than need_minutes is left out (the forecast then falls back)."""
    now = time.time()
    out = {}
    with _lock:
        for z, h in HISTORY.items():
            if not h or now - h[-1][0] > FRESH_SECONDS:
                continue
            if (now - h[0][0]) * time_scale / 60.0 < need_minutes:
                continue

            def at(minutes_ago):
                target = now - minutes_ago * 60.0 / time_scale
                best = h[0]
                for t, r in h:
                    if t <= target:
                        best = (t, r)
                    else:
                        break
                return best[1]
            out[z] = (h[-1][1], at(5), at(15))
    return out