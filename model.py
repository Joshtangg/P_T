"""Small AI model: a decision tree that predicts how crowded a place will be.

It learns from TWO sources:
  - crowd_history.csv : simulated past data (the starting point)
  - sensor_log.csv    : real readings saved from the sensor nodes (see sensor_store.py)
Call retrain() to learn again from everything saved so far.
"""
import os
import threading
from datetime import datetime

import pandas as pd
from sklearn.model_selection import train_test_split
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.tree import DecisionTreeRegressor

from simulator import ZONES, level_from_ratio, make_history, make_series, SERIES_FILE, expected_ratio

HISTORY = "crowd_history.csv"
SENSOR_LOG = "sensor_log.csv"
SENSOR_WEIGHT = 3.0          # a real sensor reading counts 3x more than one simulated history row
FEATURES = ["zone_num", "day", "hour"]
ZONE_IDS = [z["id"] for z in ZONES]
MIN_ZONE_ROWS = 100          # a building needs this many training rows before the model is trusted for it
TRAINED = set()              # buildings the current model has learned (a building the admin just added is not here yet)
AHEAD_ZONES = set()          # buildings the 15-minute forecast has learned


def refresh_zones():
    """Call after simulator.refresh_zones(): picks up buildings the admin added or deleted (no restart needed)."""
    ZONE_IDS[:] = [z["id"] for z in ZONES]


def _when(day, hour):
    """day / hour may be None (the API was asked for 'right now'): use the current time."""
    now = datetime.now()
    return (now.weekday() if day is None else day), (now.hour if hour is None else hour)


def _fallback(zone_id, day, hour):
    """A building with too little data: use the usual pattern for that kind of place until the model has learned it."""
    day, hour = _when(day, hour)
    for z in ZONES:
        if z["id"] == zone_id:
            return float(expected_ratio(z, day, hour))
    raise ValueError("Unknown zone")

if not os.path.exists(HISTORY):
    make_history()
if not os.path.exists(SERIES_FILE):
    make_series()

model = None                 # the current trained model (replaced by retrain())
STATUS = {}                  # information shown on the admin page
_lock = threading.Lock()


def load_data():
    """History + saved sensor readings in one table."""
    cols = ["zone_id", "day", "hour", "capacity", "ratio"]
    hist = pd.read_csv(HISTORY)[cols]
    hist["weight"], hist["source"] = 1.0, "history"
    parts = [hist]
    if os.path.exists(SENSOR_LOG):
        try:
            s = pd.read_csv(SENSOR_LOG)[cols]
            if len(s):
                s["weight"], s["source"] = SENSOR_WEIGHT, "sensor"
                parts.append(s)
        except (pd.errors.EmptyDataError, KeyError):
            pass
    df = pd.concat(parts, ignore_index=True)
    df["zone_num"] = df["zone_id"].str[1:].astype(int)
    return df


def _fit(df):
    m = DecisionTreeRegressor(max_depth=None, min_samples_leaf=3, random_state=0)
    m.fit(df[FEATURES], df["ratio"], sample_weight=df["weight"])
    return m


def _evaluate(df):
    """Train on 80% of the rows, test on the other 20% the model has never seen."""
    tr, te = train_test_split(df, test_size=0.2, random_state=1)
    test_model = _fit(tr)
    pred = test_model.predict(te[FEATURES])
    err = abs(pred - te["ratio"])
    same = sum(level_from_ratio(a) == level_from_ratio(b) for a, b in zip(pred, te["ratio"])) / len(te) * 100
    return {"avg_error_people": round(float((err * te["capacity"]).mean()), 1),
            "avg_error_percent": round(float(err.mean() * 100), 1),
            "level_accuracy_percent": round(float(same), 1),
            "test_rows": int(len(te)), "train_rows": int(len(tr))}


def retrain():
    """Learn again from history + all saved sensor readings. Returns the new status."""
    global model, STATUS, TRAINED
    with _lock:
        df = load_data()
        new_model = _fit(df)
        metrics = _evaluate(df)
        counts = df.groupby("zone_id").size()
        TRAINED = set(counts[counts >= MIN_ZONE_ROWS].index)
        previous = STATUS.get("metrics", {}).get("avg_error_percent")
        model = new_model            # swap in the new model
        STATUS = {
            "metrics": metrics,
            "previous_error_percent": previous,
            "history_rows": int((df["source"] == "history").sum()),
            "sensor_rows": int((df["source"] == "sensor").sum()),
            "times_trained": STATUS.get("times_trained", 0) + 1,
            "last_trained": datetime.now().isoformat(timespec="seconds"),
        }
    return STATUS


def status():
    return dict(STATUS)


def evaluate():
    return STATUS["metrics"]


def predict_ratio(zone_id, day, hour):
    if zone_id not in ZONE_IDS:
        raise ValueError("Unknown zone")
    if zone_id not in TRAINED:
        return _fallback(zone_id, day, hour)
    row = pd.DataFrame([[int(zone_id[1:]), day, hour]], columns=FEATURES)
    return float(model.predict(row)[0])


def predict_all(day, hour):
    """Predicted ratio for every building at once: {building_id: ratio}."""
    ids = [z for z in ZONE_IDS if z in TRAINED]
    out = {}
    if ids:
        rows = pd.DataFrame({"zone_num": [int(z[1:]) for z in ids], "day": day, "hour": hour})
        out = {z: float(r) for z, r in zip(ids, model.predict(rows[FEATURES]))}
    return {z: (out[z] if z in out else _fallback(z, day, hour)) for z in ZONE_IDS}


def predict_level(zone_id, day, hour):
    return level_from_ratio(predict_ratio(zone_id, day, hour))


# ====================================================================================================
# 15-MINUTE FORECAST (the "real AI signal")
# The model above only knows "zone + day + hour", so it answers "what is this place USUALLY like?".
# This model also sees what the sensors report right now and how fast it is changing, and predicts the
# crowd level 15 minutes from now. So it can warn about a surge that is just starting.
# Inputs: zone, day, hour, minute, ratio now, change over the last 5 min, change over the last 15 min.
# ====================================================================================================
AHEAD_FEATURES = ["zone_num", "day", "hour", "minute", "r0", "d1", "d3"]
AHEAD_STEPS = 3                       # 3 x 5 minutes = 15 minutes ahead
ahead_model = None
AHEAD_STATUS = {}


def _series_frame():
    df = pd.read_csv(SERIES_FILE)
    g = df.groupby(["zone_id", "dayidx"])["ratio"]
    df["r0"] = df["ratio"]
    df["d1"] = df["ratio"] - g.shift(1)
    df["d3"] = df["ratio"] - g.shift(3)
    df["target"] = g.shift(-AHEAD_STEPS)
    df["zone_num"] = df["zone_id"].str[1:].astype(int)
    df["day"] = df["dow"]
    df["tgt_hour"] = (df["hour"] * 60 + df["minute"] + 15) // 60
    return df.dropna().reset_index(drop=True)


def _fit_ahead(d):
    m = HistGradientBoostingRegressor(max_iter=150, learning_rate=0.1, random_state=0)
    m.fit(d[AHEAD_FEATURES], d["target"])
    return m


def _scores(truth, pred):
    err = (pred - truth).abs()
    lvl = sum(level_from_ratio(a) == level_from_ratio(b) for a, b in zip(pred, truth)) / max(1, len(truth)) * 100
    return {"error_percent": round(float(err.mean() * 100), 1), "level_accuracy_percent": round(float(lvl), 1)}


def train_ahead():
    """Train the forecast and TEST it fairly: the last 3 whole days are never used for training.
    It is compared with two simple methods: 'persistence' (assume nothing changes) and 'hour average'
    (the usual crowd for that place, day and hour = what the old model knows)."""
    global ahead_model, AHEAD_STATUS, AHEAD_ZONES
    df = _series_frame()
    cut = df["dayidx"].max() - 2
    tr, te = df[df["dayidx"] < cut], df[df["dayidx"] >= cut].copy()
    test_model = _fit_ahead(tr)
    te["ai"] = test_model.predict(te[AHEAD_FEATURES])
    avg = tr.groupby(["zone_id", "dow", "hour"])["ratio"].mean()
    te["hour_avg"] = [avg.get((z, d, h), tr["ratio"].mean()) for z, d, h in zip(te["zone_id"], te["dow"], te["tgt_hour"])]
    te["persist"] = te["r0"]
    rising = te[te["d3"].abs() >= 0.15]
    out = {"test_rows": int(len(te)), "test_days": 3, "surge_rows": int(len(rising))}
    for name in ("ai", "persist", "hour_avg"):
        out[name] = _scores(te["target"], te[name])
        out[name + "_surge"] = _scores(rising["target"], rising[name])
    final = _fit_ahead(df)
    with _lock:
        ahead_model = final
        AHEAD_ZONES = set(df["zone_id"])
        AHEAD_STATUS = {"metrics": out, "trained_rows": int(len(df)),
                        "last_trained": datetime.now().isoformat(timespec="seconds")}
    return AHEAD_STATUS


def ahead_status():
    return dict(AHEAD_STATUS)


def predict_ahead(day, hour, minute, recent):
    """recent = {zone_id: (ratio now, ratio 5 min ago, ratio 15 min ago)} from the sensors.
    Returns {zone_id: predicted ratio in 15 minutes} for the zones in `recent` only."""
    recent = {z: v for z, v in recent.items() if z in AHEAD_ZONES}    # a new building has no forecast training yet
    if not recent:
        return {}
    ids = list(recent)
    rows = pd.DataFrame({"zone_num": [int(z[1:]) for z in ids], "day": day, "hour": hour, "minute": minute,
                         "r0": [recent[z][0] for z in ids],
                         "d1": [recent[z][0] - recent[z][1] for z in ids],
                         "d3": [recent[z][0] - recent[z][2] for z in ids]})
    pred = ahead_model.predict(rows[AHEAD_FEATURES])
    return {z: float(min(1.1, max(0.0, r))) for z, r in zip(ids, pred)}


retrain()   # train once when the server starts
train_ahead()

if __name__ == "__main__":
    print("ACCURACY (tested on data the model never saw):")
    for k, v in evaluate().items():
        print("  ", k, "=", v)
    print("  history rows =", STATUS["history_rows"], "| sensor rows =", STATUS["sensor_rows"])
    print("\n15-MINUTE FORECAST (tested on 3 whole days never used for training):")
    for k, v in AHEAD_STATUS["metrics"].items():
        print("  ", k, "=", v)