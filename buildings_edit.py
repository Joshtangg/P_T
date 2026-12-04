"""Edit building outlines from the admin page (/admin -> "Edit building shapes").
The first time a shape is saved, the untouched file is copied to campus_original.geojson, so every building can be
reset to its original outline later. Only the outline changes: ids, names, entrances and paths stay as they are."""
import json
import math
import os
import re
import shutil
import threading
from datetime import datetime

FILE = "campus.geojson"
ORIGINAL = "campus_original.geojson"
M_LAT = 110540
M_LON = 111320 * math.cos(math.radians(7.31))
MAX_POINTS = 300
MAX_MOVE_M = 100          # a saved outline may not jump more than this from where the building is now
MAX_FROM_CAMPUS_M = 300   # a NEW building must be within this distance of an existing building
NAME_MAX = 60
_lock = threading.Lock()


DRAFT = "campus_draft.geojson"   # edits are staged here; campus.geojson (the live map) only changes on "Save all changes"
MAX_HISTORY = 100
_undo, _redo = [], []            # earlier / later versions of the draft (text), kept in memory


def _text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _current_text():
    return _text(DRAFT if os.path.exists(DRAFT) else FILE)


def _read(path):
    if path == FILE and os.path.exists(DRAFT):      # the editor always works on the draft when there is one
        path = DRAFT
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _put_draft(text):
    """Make `text` the draft. If it is the same as the live map there is nothing left to save, so the draft is removed."""
    if text == _text(FILE):
        if os.path.exists(DRAFT):
            os.remove(DRAFT)
        return
    tmp = DRAFT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, DRAFT)                # never leaves a half-written file


def _write(data):
    """Stage a change: remember the version before it (for Undo), then write the new version to the draft."""
    _undo.append(_current_text())
    del _undo[:-MAX_HISTORY]
    _redo.clear()
    _put_draft(json.dumps(data))


def draft_status():
    return {"dirty": os.path.exists(DRAFT), "can_undo": bool(_undo), "can_redo": bool(_redo), "steps": len(_undo)}


def undo():
    with _lock:
        if not _undo:
            raise ValueError("Nothing to undo.")
        _redo.append(_current_text())
        _put_draft(_undo.pop())


def redo():
    with _lock:
        if not _redo:
            raise ValueError("Nothing to redo.")
        _undo.append(_current_text())
        _put_draft(_redo.pop())


def save_all():
    """Make every staged change live (campus.geojson). The previous live map is kept as campus_previous.geojson."""
    with _lock:
        if not os.path.exists(DRAFT):
            raise ValueError("There are no changes to save.")
        shutil.copyfile(FILE, "campus_previous.geojson")
        os.replace(DRAFT, FILE)
        _undo.clear(); _redo.clear()


def discard_all():
    with _lock:
        if not os.path.exists(DRAFT):
            raise ValueError("There are no changes to discard.")
        os.remove(DRAFT)
        _undo.clear(); _redo.clear()


def ring_of(geom):
    return geom["coordinates"][0] if geom["type"] == "Polygon" else geom["coordinates"][0][0]


def _xy(p):
    return p[0] * M_LON, p[1] * M_LAT


def _area(ring):
    P = [_xy(p) for p in ring]
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(P, P[1:] + P[:1]))) / 2


def _centroid(ring):
    P = [_xy(p) for p in ring]
    return sum(p[0] for p in P) / len(P), sum(p[1] for p in P) / len(P)


def _cross(o, a, b):
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _crosses(p1, p2, p3, p4):
    d1, d2, d3, d4 = _cross(p3, p4, p1), _cross(p3, p4, p2), _cross(p1, p2, p3), _cross(p1, p2, p4)
    return d1 * d2 < 0 and d3 * d4 < 0


def validate(ring, old_ring):
    """Returns a clean closed ring [[lon, lat], ...] or raises ValueError with a message for the admin."""
    if not isinstance(ring, list) or not 3 <= len(ring) <= MAX_POINTS + 1:
        raise ValueError(f"A building needs 3 to {MAX_POINTS} corners.")
    pts = []
    for p in ring:
        if (not isinstance(p, (list, tuple)) or len(p) < 2 or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in p[:2])):
            raise ValueError("Bad coordinates.")
        pts.append([float(p[0]), float(p[1])])
    if pts[0] == pts[-1]:
        pts.pop()
    if len(pts) < 3:
        raise ValueError("A building needs at least 3 different corners.")
    if _area(pts) < 4:
        raise ValueError("The outline is too small (less than 4 square meters).")
    P = [_xy(p) for p in pts]
    n = len(P)
    for i in range(n):
        for j in range(i + 1, n):
            if abs(i - j) in (1, n - 1):
                continue
            if _crosses(P[i], P[(i + 1) % n], P[j], P[(j + 1) % n]):
                raise ValueError("The outline crosses itself. Move the corners so the lines do not cross.")
    if old_ring is not None:                  # (a brand-new building has no old outline to compare with)
        (ox, oy), (nx, ny) = _centroid(old_ring), _centroid(pts)
        if math.hypot(ox - nx, oy - ny) > MAX_MOVE_M:
            raise ValueError(f"The building moved more than {MAX_MOVE_M} m from where it was. Check the corners.")
    return pts + [pts[0]]


def _building(data, bid):
    for ft in data["features"]:
        if ft["properties"].get("kind") == "building" and ft["properties"].get("id") == bid:
            return ft
    return None


def far_entrances(data, bid, limit_m=8):
    """Entrances of this building that are now further than limit_m from its outline: [(entrance id, meters)]."""
    ring = ring_of(_building(data, bid)["geometry"])
    P = [_xy(p) for p in ring]
    out = []
    for ft in data["features"]:
        p = ft["properties"]
        if p.get("kind") == "entrance" and p.get("building") == bid:
            x, y = _xy(ft["geometry"]["coordinates"])
            best = 1e18
            for a, b in zip(P, P[1:] + P[:1]):
                dx, dy = b[0] - a[0], b[1] - a[1]
                t = 0 if dx == dy == 0 else max(0, min(1, ((x - a[0]) * dx + (y - a[1]) * dy) / (dx * dx + dy * dy)))
                best = min(best, math.hypot(x - a[0] - t * dx, y - a[1] - t * dy))
            if best > limit_m:
                out.append({"entrance": p["id"], "meters": round(best)})
    return out


def set_shape(bid, ring):
    with _lock:
        data = _read(FILE)
        ft = _building(data, bid)
        if ft is None:
            raise ValueError("Unknown building.")
        clean = validate(ring, ring_of(ft["geometry"]))
        if not os.path.exists(ORIGINAL):
            shutil.copyfile(FILE, ORIGINAL)            # keep the untouched map forever
        ft["geometry"] = {"type": "Polygon", "coordinates": [clean]}
        _write(data)
        return far_entrances(data, bid)


def reset_shape(bid):
    """Put one building back to its original outline."""
    with _lock:
        if not os.path.exists(ORIGINAL):
            raise ValueError("Nothing to reset: this building has never been edited.")
        orig = _building(_read(ORIGINAL), bid)
        data = _read(FILE)
        ft = _building(data, bid)
        if ft is not None and orig is None and ft["properties"].get("added"):
            raise ValueError("This building was added in the editor, so it has no original shape. Use Delete to remove it.")
        if orig is None or ft is None:
            raise ValueError("Unknown building.")
        ft["geometry"] = orig["geometry"]
        _write(data)
        return far_entrances(data, bid)


def edited_ids():
    """Buildings whose outline differs from the original."""
    with _lock:
        if not os.path.exists(ORIGINAL):
            return []
        o = {f["properties"]["id"]: f["geometry"] for f in _read(ORIGINAL)["features"] if f["properties"].get("kind") == "building"}
        return sorted(f["properties"]["id"] for f in _read(FILE)["features"]
                      if f["properties"].get("kind") == "building" and f["properties"]["id"] in o and o[f["properties"]["id"]] != f["geometry"])

# ---------------------------------------------------------------- add / delete a building (admin: "Add building")
def _next_building_id(data):
    """B + next number. Ids of deleted buildings are remembered in 'retired_ids' so they are never used again
    (the sensor log and the AI model still hold old rows for them)."""
    nums = [int(m.group(1)) for f in data["features"] for m in [re.fullmatch(r"B(\d+)", str(f["properties"].get("id")))] if m]
    nums += [int(m.group(1)) for r in data.get("retired_ids", []) for m in [re.fullmatch(r"B(\d+)", str(r))] if m]
    return "B%02d" % (max(nums, default=0) + 1)


def _next_entrance_id(data):
    feats = list(data["features"]) + (_read(ORIGINAL)["features"] if os.path.exists(ORIGINAL) else [])   # never reuse an original id
    nums = [int(m.group(1)) for f in feats for m in [re.fullmatch(r"E(\d+)", str(f["properties"].get("id")))] if m]
    return "E%02d" % (max(nums, default=0) + 1)


def _inside(pt, P):
    x, y = pt
    c = False
    for (x1, y1), (x2, y2) in zip(P, P[1:] + P[:1]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            c = not c
    return c


def _open_ring(ring):
    return ring[:-1] if len(ring) > 1 and ring[0] == ring[-1] else ring


def _check_place(pts, data):
    """The new outline (open list of [lon, lat]) must be on campus and must not overlap an existing building."""
    P = [_xy(p) for p in pts]
    cx, cy = _centroid(pts)
    near = False
    for ft in data["features"]:
        if ft["properties"].get("kind") != "building":
            continue
        ring = _open_ring(ring_of(ft["geometry"]))
        Q = [_xy(p) for p in ring]
        ox, oy = _centroid(ring)
        if math.hypot(ox - cx, oy - cy) <= MAX_FROM_CAMPUS_M:
            near = True
        name = (ft["properties"].get("name") or ft["properties"].get("id") or "another building").strip()
        msg = f"The new building overlaps {name}. Place its corners just outside the other building."
        if any(_inside(p, Q) for p in P) or any(_inside(q, P) for q in Q):
            raise ValueError(msg)
        n, m = len(P), len(Q)
        for i in range(n):
            for j in range(m):
                if _crosses(P[i], P[(i + 1) % n], Q[j], Q[(j + 1) % m]):
                    raise ValueError(msg)
    if not near:
        raise ValueError(f"The building is more than {MAX_FROM_CAMPUS_M} m away from the campus. Check where you clicked.")


def _auto_entrance(data, bid, pts):
    """One entrance on the new outline, at the spot closest to an existing junction / entrance (a good place to
    start a path). Returns (entrance id, nearest point id, meters to it)."""
    P = [_xy(p) for p in pts]
    best = None
    for f in data["features"]:
        if f["properties"].get("kind") not in ("node", "entrance"):
            continue
        qx, qy = _xy(f["geometry"]["coordinates"])
        for k in range(len(P)):
            a, b = P[k], P[(k + 1) % len(P)]
            la, lb = pts[k], pts[(k + 1) % len(P)]
            dx, dy = b[0] - a[0], b[1] - a[1]
            t = 0 if dx == dy == 0 else max(0, min(1, ((qx - a[0]) * dx + (qy - a[1]) * dy) / (dx * dx + dy * dy)))
            d = math.hypot(qx - a[0] - t * dx, qy - a[1] - t * dy)
            if best is None or d < best[0]:
                best = (d, [la[0] + t * (lb[0] - la[0]), la[1] + t * (lb[1] - la[1])], f["properties"]["id"])
    d, where, nearest = best if best else (0, list(pts[0]), "-")
    eid = _next_entrance_id(data)
    data["features"].append({"type": "Feature", "geometry": {"type": "Point", "coordinates": where},
                             "properties": {"kind": "entrance", "name": "Entrance", "id": eid, "building": bid}})
    return eid, nearest, round(d)


def add_building(name, ring, capacity=None):
    """Create a new building from the corners the admin clicked. The id (B..) is made here, one entrance is placed
    on its outline, and it is marked 'added' so the admin can delete it again. Returns {"id", "entrance", "info"}."""
    name = " ".join(str(name or "").split())
    if not 2 <= len(name) <= NAME_MAX:
        raise ValueError(f"Type a building name (2 to {NAME_MAX} characters).")
    if any(c in name for c in '<>"\\'):
        raise ValueError("The name may not contain the characters < > \" or a backslash.")
    cap = None
    if capacity not in (None, ""):
        try:
            if isinstance(capacity, bool):
                raise ValueError
            cap = int(float(capacity))
        except (TypeError, ValueError):
            raise ValueError("Capacity must be a whole number (or leave it empty).")
        if not 1 <= cap <= 5000:
            raise ValueError("Capacity must be between 1 and 5000 people.")
    with _lock:
        data = _read(FILE)
        if any(f["properties"].get("kind") == "building" and (f["properties"].get("name") or "").strip().upper() == name.upper()
               for f in data["features"]):
            raise ValueError("A building with this name already exists.")
        clean = validate(ring, None)              # closed ring, or ValueError with a message
        _check_place(clean[:-1], data)
        bid = _next_building_id(data)
        if not os.path.exists(ORIGINAL):
            shutil.copyfile(FILE, ORIGINAL)       # keep the untouched map forever
        props = {"kind": "building", "name": name, "id": bid, "added": True}
        if cap:
            props["capacity"] = cap
        data["features"].append({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [clean]}, "properties": props})
        eid, nearest, dist = _auto_entrance(data, bid, clean[:-1])
        _write(data)
    info = (f"{name} was added as {bid}" + (f" (capacity {cap} people)" if cap else "") + f".\n\n"
            f"An entrance ({eid}, blue dot) was placed on its outline, about {dist} m from {nearest}. Next:\n"
            f"1. Drag the blue dot if the door is somewhere else.\n"
            f"2. Use \"Draw / connect path\" to join {eid} to a nearby path. Until it is connected, the building is on the map "
            f"but cannot be chosen as a route start or destination.\n"
            f"3. Run the sensor node (or real counters) so it reports as {bid}. Until it has enough sensor data, "
            f"the AI uses the typical weekday pattern for it.")
    return {"id": bid, "entrance": eid, "info": info}


def delete_building(bid):
    """Delete a building (an original one or one added in the editor), with its entrances and the paths attached to
    those entrances. The id is retired so a new building never reuses it. Undo / Revert ALL bring it back."""
    with _lock:
        data = _read(FILE)
        ft = _building(data, bid)
        if ft is None:
            raise ValueError("Unknown building.")
        if not os.path.exists(ORIGINAL):
            shutil.copyfile(FILE, ORIGINAL)
        ents = {f["properties"]["id"] for f in data["features"]
                if f["properties"].get("kind") == "entrance" and f["properties"].get("building") == bid}
        keep, paths = [], 0
        for f in data["features"]:
            p = f["properties"]
            if f is ft or (p.get("kind") == "entrance" and p.get("id") in ents):
                continue
            if p.get("kind") == "edge" and (p.get("from") in ents or p.get("to") in ents):
                paths += 1
                continue
            keep.append(f)
        data["features"] = keep
        data.setdefault("retired_ids", []).append(bid)
        _write(data)
    name = (ft["properties"].get("name") or bid).strip()
    return f"{name} ({bid}) was deleted, with {len(ents)} entrance(s) and {paths} attached path(s)."


def revert_all():
    """Put the WHOLE map back to campus_original.geojson (every edited / added building, path and point is undone).
    The current map is saved first as campus_before_revert_<date>.geojson. Ids of added buildings are remembered so they
    are never reused. Returns the backup file name."""
    with _lock:
        if not os.path.exists(ORIGINAL):
            raise ValueError("Nothing to revert: no map edit has been saved yet.")
        now = _read(FILE)
        backup = os.path.join(os.path.dirname(FILE) or ".", "campus_before_revert_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".geojson")
        shutil.copyfile(FILE, backup)
        retired = set(now.get("retired_ids", []))
        retired |= {f["properties"]["id"] for f in now["features"]
                    if f["properties"].get("kind") == "building" and f["properties"].get("added")}
        data = _read(ORIGINAL)
        if retired:
            data["retired_ids"] = sorted(retired)
        _write(data)
        return os.path.basename(backup)