"""CampusNav backend (Flask). Run:  python app.py   then open http://127.0.0.1:5000

IoT + AI flow:
  sensor_node.py --POST--> /api/sensor --> sensor_store (live readings + sensor_log.csv)
  sensor_log.csv --> model.retrain() --> better AI predictions
  live readings + AI predictions --> crowd levels --> routing.crowd_penalties() --> route
"""
import hmac
import json
import os
import secrets
import threading
import time
from datetime import datetime
from functools import wraps

from flask import Flask, jsonify, request, render_template, session, redirect, url_for

import buildings_edit
import paths_edit
import closures
import model as ai_model
import sensor_store
import simulator
from model import (predict_ratio, predict_all as model_predict_all, retrain, status as model_status,
                   predict_ahead, ahead_status)
from routing import CampusGraph
from simulator import live_counts, level_from_ratio, ZONES, capacity_of

app = Flask(__name__)
campus = CampusGraph("campus.geojson")

# ---------------------------------------------------------------- security settings
# Set these in the environment before running (see README). The demo defaults below only exist so the
# project runs out of the box; a warning is printed when they are used. Change them for a real deployment.
DEMO_PASSWORD = "campusnav-admin"
DEMO_SENSOR_KEY = "campusnav-sensor-key"
ADMIN_PASSWORD = os.environ.get("CAMPUSNAV_ADMIN_PASSWORD", DEMO_PASSWORD)
SENSOR_API_KEY = os.environ.get("CAMPUSNAV_SENSOR_KEY", DEMO_SENSOR_KEY)
app.secret_key = os.environ.get("CAMPUSNAV_SECRET_KEY") or secrets.token_hex(32)   # signs the login cookie
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")


def _same(a, b):
    """Compare two secrets without leaking how many characters matched."""
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def admin_required(view):
    """Only a logged-in admin may open this. Pages go to /login, API calls get a 401 error."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        if session.get("admin"):
            return view(*args, **kwargs)
        if request.path.startswith("/api/"):
            return jsonify({"error": "admin login required"}), 401
        return redirect(url_for("login", next=request.path))
    return wrapper

ZONE_BY_ID = {z["id"]: z for z in ZONES}
# Demo clock speed for the forecast: 1 = real time (needs 15 real minutes of sensor history).
# Set CAMPUSNAV_TIME_SCALE=30 for a quick demo (1 real second counts as 30 seconds).
TIME_SCALE = float(os.environ.get("CAMPUSNAV_TIME_SCALE", "1"))
AUTO_RETRAIN_ROWS = 300        # retrain automatically after this many new saved sensor rows
_retraining = False

_cache = {}   # (day, hour) -> (time, simulated counts). Keeps numbers from flickering for 10 seconds


def simulated_snapshot(day, hour):
    key = (day, hour)
    now = time.time()
    if key not in _cache or now - _cache[key][0] > 10:
        _cache[key] = (now, [dict(c, source="simulated") for c in live_counts(day, hour)])
    return _cache[key][1]


def crowd_snapshot(day, hour, now=False):
    """Crowd numbers for every building.
    now=True  -> use the real readings from the sensor nodes (a building without a fresh reading falls back to simulated).
    now=False -> simulated numbers for the chosen day and hour."""
    sim = simulated_snapshot(day, hour)
    if not now:
        return sim
    fresh = sensor_store.fresh()
    out = []
    for c in sim:
        r = fresh.get(c["id"])
        if r:
            ratio = r["ratio"]
            out.append(dict(c, count=round(r["count"]), ratio=round(ratio, 2),
                            level=level_from_ratio(ratio), source="sensor"))
        else:
            out.append(c)
    return out


def ai_ratios(day, hour, now):
    """What the AI expects. For 'Right now' it uses the 15-minute FORECAST for every building whose sensor has
    enough recent history (it sees the trend, so it can spot a surge that is just starting). Other buildings,
    and any chosen future time, use the usual hour-of-day prediction."""
    ratios = model_predict_all(day, hour)
    if now:
        recent = sensor_store.recent_ratios(TIME_SCALE)
        if recent:
            ratios.update(predict_ahead(day, hour, datetime.now().minute, recent))
    return ratios


def routing_levels(source, day, hour, now):
    """Crowd level per building used to avoid crowded paths.
    source: 'sensors' = what the sensors see now, 'ai' = what the model predicts,
            'smart'   = the BUSIER of the two (sensors catch sudden surges, AI knows the usual rush before it starts)."""
    live = {c["id"]: c["ratio"] for c in crowd_snapshot(day, hour, now)}
    ai = ai_ratios(day, hour, now)
    if source == "sensors":
        ratios = live
    elif source == "ai":
        ratios = ai
    else:
        ratios = {z: max(live[z], ai[z]) for z in live}
    return {z: level_from_ratio(r) for z, r in ratios.items()}


def read_when():
    day = request.args.get("day", type=int)
    hour = request.args.get("hour", type=int)
    now = request.args.get("now", "0") == "1" or (day is None and hour is None)
    return day, hour, now


# Visitor Mode: preset tours (sample stops, edit the IDs to change a tour)
TOURS = {
    "enrollment": {"title": "Enrollment", "stops": ["B50", "B10", "B03", "B07", "B16"]},
    "graduation": {"title": "Graduation", "stops": ["B50", "B10", "B13", "B02", "B16"]},
    "exams":      {"title": "Entrance exams", "stops": ["B50", "B01", "B17", "B11", "B07"]},
}


def crowd_penalties_for(skip, day, hour, now, source):
    return campus.crowd_penalties(routing_levels(source, day, hour, now), skip=skip)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/geojson")
def geojson():
    with open(buildings_edit.FILE, encoding="utf-8") as f:
        return jsonify(json.load(f))


@app.route("/api/geojson_draft")
@admin_required
def geojson_draft():
    """Admin: the map including changes that are not saved yet."""
    return jsonify(buildings_edit._read(buildings_edit.FILE))


@app.route("/api/places")
def places():
    return jsonify(campus.places())


# ---------------------------------------------------------------- IoT: sensor data in
@app.route("/api/sensor", methods=["POST"])
def sensor():
    """Sensor nodes send people counts here.
    Needs the header  X-API-Key: <sensor key>  (set CAMPUSNAV_SENSOR_KEY on the server and the sensor node).
    One reading : {"zone": "B16", "count": 87, "sensor": "B16-door-counter"}
    Several     : {"readings": [ ... ]}
    Optional per reading: "day", "hour" (the device's clock) and "demo": true (show it, but don't save it for training)."""
    if not _same(request.headers.get("X-API-Key", ""), SENSOR_API_KEY):
        return jsonify({"error": "invalid or missing sensor API key"}), 401
    data = request.get_json(force=True, silent=True) or {}
    readings = data.get("readings", [data])
    accepted = 0
    for r in readings:
        z = ZONE_BY_ID.get(r.get("zone"))
        count = r.get("count")
        if not z or not isinstance(count, (int, float)) or isinstance(count, bool) or count < 0:
            continue
        cap = capacity_of(z["name"])
        if count > cap * 3:        # impossible reading, ignore it
            continue
        sensor_store.record(z["id"], z["name"], count, cap, r.get("sensor", ""),
                            day=r.get("day"), hour=r.get("hour"), save=not r.get("demo", False))
        accepted += 1
    if accepted == 0:
        return jsonify({"error": "no valid readings"}), 400
    maybe_retrain()
    return jsonify({"ok": True, "accepted": accepted})


@app.route("/api/sensors")
def sensors():
    """Which sensors are reporting."""
    fresh = sensor_store.fresh()
    ages = [time.time() - r["time"] for r in fresh.values()]
    return jsonify({"online": len(fresh), "total": len(ZONES),
                    "last_seen_seconds": round(min(ages), 1) if ages else None,
                    "new_rows_since_train": sensor_store.new_rows_since_train,
                    "auto_retrain_at": AUTO_RETRAIN_ROWS})


# ---------------------------------------------------------------- AI: retraining
def do_retrain():
    global _retraining
    try:
        retrain()
        sensor_store.reset_counter()
    finally:
        _retraining = False


def maybe_retrain():
    """Retrain in the background once enough new sensor rows were saved."""
    global _retraining
    if sensor_store.new_rows_since_train >= AUTO_RETRAIN_ROWS and not _retraining:
        _retraining = True
        threading.Thread(target=do_retrain, daemon=True).start()


@app.route("/api/retrain", methods=["POST"])
@admin_required
def retrain_now():
    global _retraining
    if _retraining:
        return jsonify({"error": "already training"}), 409
    _retraining = True
    do_retrain()
    return jsonify(model_status())


@app.route("/api/model")
@admin_required
def model_info():
    s = model_status()
    s["training_now"] = _retraining
    s["forecast"] = ahead_status()
    s["forecast_ready_buildings"] = len(sensor_store.recent_ratios(TIME_SCALE))
    s["new_rows_since_train"] = sensor_store.new_rows_since_train
    s["auto_retrain_at"] = AUTO_RETRAIN_ROWS
    return jsonify(s)


@app.route("/api/accuracy")
@admin_required
def accuracy():
    return jsonify(model_status()["metrics"])


# ---------------------------------------------------------------- routes
@app.route("/api/route")
def route():
    start = request.args.get("from", "")
    end = request.args.get("to", "")
    accessible = request.args.get("accessible", "0") == "1"
    source = request.args.get("source", "smart")
    crowd = None
    if request.args.get("avoid", "0") == "1":
        day, hour, now = read_when()
        crowd = crowd_penalties_for((start, end), day, hour, now, source)
    result = campus.route(start, end, accessible_only=accessible, crowd=crowd, closures=closures.active())
    if "avoid_crowd" in result:
        result["crowd_source"] = source
        _, _, now = read_when()
        result["forecast_buildings"] = len(sensor_store.recent_ratios(TIME_SCALE)) if (now and source != "sensors") else 0
    return jsonify(result), (400 if "error" in result else 200)


@app.route("/api/crowd")
def crowd():
    """Crowd numbers. Optional: ?day=1&hour=12 (day 0=Mon). Add &now=1 to use the live sensor readings."""
    day, hour, now = read_when()
    return jsonify(crowd_snapshot(day, hour, now))


@app.route("/api/predict")
def predict():
    """AI prediction. Example: /api/predict?zone=B16&day=1&hour=12"""
    zone = request.args.get("zone", "")
    day = request.args.get("day", type=int, default=0)
    hour = request.args.get("hour", type=int, default=12)
    try:
        r = predict_ratio(zone, day, hour)
    except Exception:
        return jsonify({"error": "Unknown zone"}), 400
    return jsonify({"zone": zone, "day": day, "hour": hour,
                    "ratio": round(r, 2), "level": level_from_ratio(r)})


@app.route("/api/predict_all")
def predict_all():
    """AI prediction for every zone. Example: /api/predict_all?day=1&hour=12"""
    day = request.args.get("day", type=int, default=0)
    hour = request.args.get("hour", type=int, default=12)
    ratios = model_predict_all(day, hour)
    out = []
    for z in ZONES:
        r = ratios[z["id"]]
        cap = capacity_of(z["name"])
        out.append({"id": z["id"], "name": z["name"], "capacity": cap,
                    "count": int(r * cap), "ratio": round(r, 2), "level": level_from_ratio(r)})
    return jsonify(out)


@app.route("/api/tours")
def tours():
    names = {b["id"]: b["name"] for b in campus.places()}
    return jsonify([{"key": k, "title": t["title"], "stops": [names.get(s, s) for s in t["stops"]]}
                    for k, t in TOURS.items()])


@app.route("/api/tour")
def tour():
    """Route through every stop of a preset tour. Example: /api/tour?name=enrollment&accessible=1"""
    t = TOURS.get(request.args.get("name", ""))
    if not t:
        return jsonify({"error": "Unknown tour"}), 400
    accessible = request.args.get("accessible", "0") == "1"
    crowd = None
    if request.args.get("avoid", "0") == "1":
        day, hour, now = read_when()
        crowd = crowd_penalties_for(tuple(t["stops"]), day, hour, now, request.args.get("source", "smart"))
    legs, total = [], 0
    notices = closures.active()
    for a_id, b_id in zip(t["stops"], t["stops"][1:]):
        r = campus.route(a_id, b_id, accessible_only=accessible, crowd=crowd, closures=notices)
        if "error" in r:
            return jsonify({"error": f"{r['from'] if 'from' in r else a_id} to {b_id}: {r['error']}"}), 400
        legs.append({"from": r["from"], "to": r["to"], "distance_m": r["distance_m"],
                     "coordinates": r["coordinates"]})
        total += r["distance_m"]
    return jsonify({"title": t["title"], "legs": legs, "distance_m": total,
                    "minutes": max(1, round(total / 84))})


# ---------------------------------------------------------------- construction notices
@app.route("/api/closures")
def closures_list():
    """Public: the paths that are closed or slow right now (the navigator draws them and routes around them)."""
    out = []
    names = {b["id"]: b["name"] for b in campus.places()}
    for key, c in closures.active().items():
        if key in campus.buildings:                      # a whole building under construction
            ring = campus.building_geometry(key)
            if ring:
                out.append(dict(c, edge_id=key, kind="building", name=campus.buildings[key]["name"], coordinates=ring))
        else:
            coords = campus.edge_geometry(key)
            if coords:
                out.append(dict(c, edge_id=key, kind="path", coordinates=coords))
    return jsonify(out)


@app.route("/api/closures", methods=["POST"])
@admin_required
def closures_set():
    data = request.get_json(silent=True) or {}
    edge_id = data.get("edge_id")
    if edge_id not in campus.edge_ids() and edge_id not in campus.buildings:
        return jsonify({"error": "unknown path or building"}), 400
    try:
        closures.set_closure(edge_id, data.get("status"), str(data.get("reason", "")), str(data.get("until", "")))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"ok": True})


@app.route("/api/closures/<edge_id>", methods=["DELETE"])
@admin_required
def closures_remove(edge_id):
    return jsonify({"ok": closures.remove(edge_id)})


# ---------------------------------------------------------------- admin: edit building outlines
def reload_campus():
    """Rebuild the routing graph after the map changed (outline, path, or a building added / deleted), and reload the
    list of buildings the sensors and the AI know about, so a new building works without restarting the server."""
    global campus, ZONE_BY_ID
    campus = CampusGraph(buildings_edit.FILE)
    simulator.refresh_zones(buildings_edit.FILE)
    ai_model.refresh_zones()
    ZONE_BY_ID = {z["id"]: z for z in ZONES}
    _cache.clear()


@app.route("/api/building_shape", methods=["GET"])
@admin_required
def building_shapes_edited():
    return jsonify({"edited": buildings_edit.edited_ids()})


@app.route("/api/building_shape", methods=["POST"])
@admin_required
def building_shape_save():
    data = request.get_json(silent=True) or {}
    try:
        far = buildings_edit.set_shape(data.get("id"), data.get("coordinates"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    reload_campus()
    return jsonify({"ok": True, "far_entrances": far})


@app.route("/api/building_shape/<bid>", methods=["DELETE"])
@admin_required
def building_shape_reset(bid):
    try:
        far = buildings_edit.reset_shape(bid)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    reload_campus()
    return jsonify({"ok": True, "far_entrances": far})


@app.route("/api/building_add", methods=["POST"])
@admin_required
def building_add():
    """Admin: add a new building. Body: {"name": "...", "capacity": 120 (optional), "coordinates": [[lon, lat], ...]}"""
    data = request.get_json(silent=True) or {}
    try:
        res = buildings_edit.add_building(data.get("name"), data.get("coordinates"), data.get("capacity"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    reload_campus()
    return jsonify({"ok": True, "id": res["id"], "entrance": res["entrance"], "info": res["info"]})


@app.route("/api/building_add/<bid>", methods=["DELETE"])
@admin_required
def building_delete(bid):
    """Admin: delete a building (original or added) with its entrances and their paths."""
    try:
        info = buildings_edit.delete_building(bid)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    reload_campus()
    return jsonify({"ok": True, "info": info})


@app.route("/api/map_revert", methods=["POST"])
@admin_required
def map_revert():
    """Admin: undo EVERY map edit (back to campus_original.geojson). A backup of the current map is saved first."""
    try:
        backup = buildings_edit.revert_all()
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    reload_campus()
    keep = campus.edge_ids() | campus.building_ids()
    for eid in list(closures.active()):                 # construction notices on paths / buildings that no longer exist
        if eid not in keep:
            closures.remove(eid)
    return jsonify({"ok": True, "info": "The map is back to the original (not live yet: press Save all changes). A backup of the live map was saved as " + backup + "."})


# ---------------------------------------------------------------- admin: edit walking paths
@app.route("/api/path_shape", methods=["GET"])
@admin_required
def path_shapes_edited():
    return jsonify({"edited": paths_edit.edited_ids()})


@app.route("/api/path_shape", methods=["POST"])
@admin_required
def path_shape_save():
    data = request.get_json(silent=True) or {}
    try:
        far = paths_edit.set_path(data.get("id"), data.get("coordinates"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    reload_campus()
    return jsonify({"ok": True, "far_entrances": far})


@app.route("/api/point_add", methods=["POST"])
@admin_required
def point_add():
    data = request.get_json(silent=True) or {}
    try:
        info = paths_edit.add_point(data.get("kind"), data.get("coordinates"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    reload_campus()
    return jsonify({"ok": True, "info": info})


@app.route("/api/path_draw", methods=["POST"])
@admin_required
def path_draw():
    data = request.get_json(silent=True) or {}
    try:
        info = paths_edit.draw_path(data.get("coordinates"), data.get("start"), data.get("end"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    reload_campus()
    return jsonify({"ok": True, "info": info})


@app.route("/api/path_add", methods=["POST"])
@admin_required
def path_add():
    data = request.get_json(silent=True) or {}
    try:
        eid = paths_edit.add_path(data.get("from"), data.get("to"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    reload_campus()
    return jsonify({"ok": True, "id": eid})


@app.route("/api/path_shape/<eid>", methods=["DELETE"])
@admin_required
def path_shape_reset(eid):
    try:
        far = paths_edit.reset_path(eid)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    reload_campus()
    return jsonify({"ok": True, "far_entrances": far})


@app.route("/api/path_delete/<eid>", methods=["DELETE"])
@admin_required
def path_delete(eid):
    try:
        paths_edit.delete_path(eid)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    reload_campus()
    return jsonify({"ok": True, "info": "Path " + eid + " was deleted."})


@app.route("/api/point_delete/<nid>", methods=["DELETE"])
@admin_required
def point_delete(nid):
    try:
        ids = paths_edit.delete_point(nid)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    reload_campus()
    return jsonify({"ok": True, "info": ("Entrance " if nid.startswith("E") else "Junction ") + nid + " was deleted" + (" together with path(s) " + ", ".join(ids) if ids else "") + "."})


# ---------------------------------------------------------------- admin: undo / redo / save all
def _clean_closures():
    keep = campus.edge_ids() | campus.building_ids()
    for eid in list(closures.active()):                 # construction notices on paths / buildings that no longer exist
        if eid not in keep:
            closures.remove(eid)


@app.route("/api/draft", methods=["GET"])
@admin_required
def draft_status():
    return jsonify(buildings_edit.draft_status())


@app.route("/api/draft/<action>", methods=["POST"])
@admin_required
def draft_action(action):
    fn = {"undo": buildings_edit.undo, "redo": buildings_edit.redo,
          "save": buildings_edit.save_all, "discard": buildings_edit.discard_all}.get(action)
    if fn is None:
        return jsonify({"error": "Unknown action."}), 404
    try:
        fn()
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if action in ("save", "discard"):
        reload_campus()
        _clean_closures()
    return jsonify({"ok": True, **buildings_edit.draft_status()})


# ---------------------------------------------------------------- admin: move entrances / junctions
@app.route("/api/point_shape", methods=["GET"])
@admin_required
def point_shapes_edited():
    return jsonify({"edited": paths_edit.edited_point_ids()})


@app.route("/api/point_shape", methods=["POST"])
@admin_required
def point_shape_save():
    data = request.get_json(silent=True) or {}
    try:
        far, info = paths_edit.set_point_info(data.get("id"), data.get("coordinates"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    reload_campus()
    return jsonify({"ok": True, "far_entrances": far, "info": info})


@app.route("/api/point_shape/<nid>", methods=["DELETE"])
@admin_required
def point_shape_reset(nid):
    try:
        far = paths_edit.reset_point(nid)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    reload_campus()
    return jsonify({"ok": True, "far_entrances": far})


@app.route("/map3d")
def map3d():
    return render_template("map3d.html")


_failed = {}   # ip -> (count, time of last failure): slows down password guessing


@app.route("/login", methods=["GET", "POST"])
def login():
    error = ""
    nxt = request.values.get("next", "/admin")
    if not nxt.startswith("/") or nxt.startswith("//"):
        nxt = "/admin"
    if request.method == "POST":
        ip = request.remote_addr or "?"
        count, last = _failed.get(ip, (0, 0))
        if count >= 5 and time.time() - last < 60:
            error = "Too many attempts. Wait a minute and try again."
        elif _same(request.form.get("password", ""), ADMIN_PASSWORD):
            _failed.pop(ip, None)
            session.clear()
            session["admin"] = True
            return redirect(nxt)
        else:
            _failed[ip] = (count + 1, time.time())
            error = "Wrong password."
    return render_template("login.html", error=error, next=nxt), (401 if error else 200)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/admin")
@admin_required
def admin():
    return render_template("admin.html")


if __name__ == "__main__":
    if ADMIN_PASSWORD == DEMO_PASSWORD or SENSOR_API_KEY == DEMO_SENSOR_KEY:
        print("WARNING: using the demo admin password / sensor key. Set CAMPUSNAV_ADMIN_PASSWORD and "
              "CAMPUSNAV_SENSOR_KEY before deploying (see README).")
    # host 0.0.0.0 lets a phone on the same Wi-Fi open the app (needed for QR scanning).
    # debug is OFF on purpose: debug mode on a shared network is unsafe. Set debug=True only while coding on your own.
    try:
        from waitress import serve          # production server (pip install waitress)
        print("Serving with waitress on http://0.0.0.0:5000")
        serve(app, host="0.0.0.0", port=5000, threads=8)
    except ImportError:
        print("waitress not installed: using the Flask development server (fine for a demo).")
        app.run(debug=False, host="0.0.0.0", port=5000, threaded=True)