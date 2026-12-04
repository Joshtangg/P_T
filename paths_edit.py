"""Edit walking paths from the admin page (/admin -> "Edit paths").
Moving the END of a path moves the junction (or entrance) it is attached to, and every other path that shares that
junction follows, so the network stays connected. Lengths of every changed path are recalculated, so walking distances
and times stay correct. The untouched map is kept in campus_original.geojson (same file as the building editor)."""
import math
import os
import re
import shutil

import buildings_edit as be
import closures

MAX_POINTS = 300
MAX_END_MOVE_M = 50       # a junction may not jump further than this in one save
MAX_NEW_PATH_M = 150     # a new path may join two points at most this far apart
MAX_BEND_MOVE_M = 100     # a bend may not jump further than this from the old path


def _xy(p):
    return p[0] * be.M_LON, p[1] * be.M_LAT


def length_m(coords):
    return round(sum(math.hypot(_xy(b)[0] - _xy(a)[0], _xy(b)[1] - _xy(a)[1]) for a, b in zip(coords, coords[1:])), 1)


def _edge(data, eid):
    for ft in data["features"]:
        if ft["properties"].get("kind") == "edge" and ft["properties"].get("id") == eid:
            return ft
    return None


def _point(data, nid):
    for ft in data["features"]:
        if ft["properties"].get("kind") in ("node", "entrance") and ft["properties"].get("id") == nid:
            return ft
    return None


def _dist(a, b):
    (ax, ay), (bx, by) = _xy(a), _xy(b)
    return math.hypot(ax - bx, ay - by)


def validate(coords, old):
    """Clean list of [lon, lat] (at least 2 points) or ValueError with a message for the admin."""
    if not isinstance(coords, list) or not 2 <= len(coords) <= MAX_POINTS:
        raise ValueError(f"A path needs 2 to {MAX_POINTS} points.")
    pts = []
    for p in coords:
        if (not isinstance(p, (list, tuple)) or len(p) < 2
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in p[:2])):
            raise ValueError("Bad coordinates.")
        q = [float(p[0]), float(p[1])]
        if not pts or q != pts[-1]:
            pts.append(q)
    if len(pts) < 2 or length_m(pts) < 1:
        raise ValueError("The path is too short (less than 1 meter).")
    if _dist(pts[0], old[0]) > MAX_END_MOVE_M or _dist(pts[-1], old[-1]) > MAX_END_MOVE_M:
        raise ValueError(f"A junction moved more than {MAX_END_MOVE_M} m. Check the end points.")
    if any(min(_dist(p, q) for q in old) > MAX_BEND_MOVE_M for p in pts):
        raise ValueError(f"A point is more than {MAX_BEND_MOVE_M} m away from the old path.")
    return pts


def _apply(data, eid, new):
    """Write the new geometry, move the junctions and make the neighbouring paths follow. Returns moved point ids."""
    ft = _edge(data, eid)
    old = ft["geometry"]["coordinates"]
    p = ft["properties"]
    moved = []
    for node_id, idx in ((p["from"], 0), (p["to"], -1)):
        if new[idx] == old[idx]:
            continue                                      # this end did not move
        pt = list(new[idx])
        node = _point(data, node_id)
        if node:
            node["geometry"]["coordinates"] = pt
            moved.append(node_id)
        for other in data["features"]:
            op = other["properties"]
            if other is ft or op.get("kind") != "edge":
                continue
            c = other["geometry"]["coordinates"]
            hit = False
            if op["from"] == node_id:
                c[0] = pt; hit = True
            if op["to"] == node_id:
                c[-1] = pt; hit = True
            if hit:
                op["length_m"] = length_m(c)
    ft["geometry"]["coordinates"] = new
    p["length_m"] = length_m(new)
    return moved


def _far(data, moved):
    out = []
    for nid in moved:
        node = _point(data, nid)
        b = node["properties"].get("building") if node["properties"].get("kind") == "entrance" else None
        if b:
            out += [e for e in be.far_entrances(data, b) if e["entrance"] == nid]
    return out


def set_path(eid, coords):
    with be._lock:
        data = be._read(be.FILE)
        ft = _edge(data, eid)
        if ft is None:
            raise ValueError("Unknown path.")
        clean = validate(coords, ft["geometry"]["coordinates"])
        if not os.path.exists(be.ORIGINAL):
            shutil.copyfile(be.FILE, be.ORIGINAL)
        moved = _apply(data, eid, clean)
        be._write(data)
        return _far(data, moved)


def reset_path(eid):
    """Put one path back to its original shape (its junctions and the paths attached to them follow)."""
    with be._lock:
        if not os.path.exists(be.ORIGINAL):
            raise ValueError("Nothing to reset: no path has been edited yet.")
        orig_data = be._read(be.ORIGINAL)
        orig = _edge(orig_data, eid)
        data = be._read(be.FILE)
        cur = _edge(data, eid)
        if cur is None:
            raise ValueError("Unknown path.")
        if cur["properties"].get("split"):
            raise ValueError("This path was split by a junction. Reset that junction (click it, then Reset) to join the pieces again.")
        if orig is None:                                  # a path you added: removing it is its "reset"
            data["features"].remove(cur)
            be._write(data)
            return []
        moved = _apply(data, eid, [list(c) for c in orig["geometry"]["coordinates"]])
        # every path that is now exactly its original shape gets its original stored length back
        by_id = {f["properties"]["id"]: f for f in orig_data["features"] if f["properties"].get("kind") == "edge"}
        for ft in data["features"]:
            if ft["properties"].get("kind") == "edge":
                o = by_id.get(ft["properties"]["id"])
                if o and o["geometry"]["coordinates"] == ft["geometry"]["coordinates"]:
                    ft["properties"]["length_m"] = o["properties"]["length_m"]
        be._write(data)
        return _far(data, moved)


def edited_ids():
    with be._lock:
        if not os.path.exists(be.ORIGINAL):
            return []
        o = {f["properties"]["id"]: f["geometry"] for f in be._read(be.ORIGINAL)["features"] if f["properties"].get("kind") == "edge"}
        return sorted(f["properties"]["id"] for f in be._read(be.FILE)["features"]
                      if f["properties"].get("kind") == "edge" and o.get(f["properties"]["id"]) != f["geometry"])


# ---------------------------------------------------------------- move one entrance / junction directly
def _clean_point(coord, old):
    """One clean [lon, lat] or ValueError with a message for the admin."""
    if (not isinstance(coord, (list, tuple)) or len(coord) < 2
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in coord[:2])):
        raise ValueError("Bad coordinates.")
    pt = [float(coord[0]), float(coord[1])]
    if _dist(pt, old) > MAX_END_MOVE_M:
        raise ValueError(f"A point moved more than {MAX_END_MOVE_M} m. Check the position.")
    return pt


def _apply_point(data, nid, pt):
    """Move the point and make every path that starts or ends at it follow. Lengths are recalculated."""
    _point(data, nid)["geometry"]["coordinates"] = list(pt)
    for ft in data["features"]:
        op = ft["properties"]
        if op.get("kind") != "edge":
            continue
        c = ft["geometry"]["coordinates"]
        hit = False
        if op.get("from") == nid:
            c[0] = list(pt); hit = True
        if op.get("to") == nid:
            c[-1] = list(pt); hit = True
        if hit:
            op["length_m"] = length_m(c)


def set_point_info(nid, coord):
    """Move one entrance / junction. If it is dropped on top of another point (within MERGE_M) the two are merged.
    Returns (entrances that are now far from their building, message or '')."""
    with be._lock:
        data = be._read(be.FILE)
        node = _point(data, nid)
        if node is None:
            raise ValueError("Unknown entrance or junction.")
        pt = _clean_point(coord, node["geometry"]["coordinates"])
        if not os.path.exists(be.ORIGINAL):
            shutil.copyfile(be.FILE, be.ORIGINAL)
        other = _merge_target(data, nid, pt)
        if other is not None:
            info = _merge(data, nid, other, pt)
            kept = nid if _point(data, nid) else other["properties"]["id"]
            be._write(data)
            return _far(data, [kept]), info
        _apply_point(data, nid, pt)
        be._write(data)
        return _far(data, [nid]), ""


def set_point(nid, coord):
    return set_point_info(nid, coord)[0]


def reset_point(nid):
    """Put one entrance / junction back where it was originally (paths attached to it follow)."""
    with be._lock:
        if not os.path.exists(be.ORIGINAL):
            raise ValueError("Nothing to reset: nothing has been edited yet.")
        orig_data = be._read(be.ORIGINAL)
        orig = _point(orig_data, nid)
        data = be._read(be.FILE)
        cur = _point(data, nid)
        if cur is None:
            raise ValueError("Unknown entrance or junction.")
        if orig is None and cur["properties"].get("split"):      # a junction that cut a path in two: join the pieces again
            mine = [f for f in data["features"] if f["properties"].get("kind") == "edge" and nid in (f["properties"].get("from"), f["properties"].get("to"))]
            first = next((f for f in mine if f["properties"].get("to") == nid and f["properties"].get("split")), None)
            second = next((f for f in mine if f["properties"].get("from") == nid and f["properties"].get("split")), None)
            if len(mine) != 2 or first is None or second is None:
                raise ValueError("Other paths are connected to this junction. Reset those paths first, then reset this junction to join the path back together.")
            j = len(first["geometry"]["coordinates"]) - 1                    # index of the joint
            joined = first["geometry"]["coordinates"][:-1] + second["geometry"]["coordinates"]
            if 0 < j < len(joined) - 1 and _seg_dist(joined[j], joined[j - 1], joined[j + 1]) < 0.05:
                del joined[j]                                                  # joint still on the straight line: drop it
            first["geometry"]["coordinates"] = joined
            first["properties"]["to"] = second["properties"]["to"]
            first["properties"]["length_m"] = length_m(first["geometry"]["coordinates"])
            first["properties"].pop("split", None)
            closures.remove(second["properties"]["id"])
            data["features"] = [f for f in data["features"] if f is not cur and f is not second]
            be._write(data)
            return []
        if orig is None:                                  # a point you added: removing it (and its new paths) is its "reset"
            old_edges = {f["properties"]["id"] for f in orig_data["features"] if f["properties"].get("kind") == "edge"}
            mine = [f for f in data["features"] if f["properties"].get("kind") == "edge" and nid in (f["properties"].get("from"), f["properties"].get("to"))]
            if any(f["properties"]["id"] in old_edges for f in mine):
                raise ValueError("This point belongs to original paths, so it can not be removed.")
            data["features"] = [f for f in data["features"] if f is not cur and f not in mine]
            be._write(data)
            return []
        _apply_point(data, nid, orig["geometry"]["coordinates"])
        by_id = {f["properties"]["id"]: f for f in orig_data["features"] if f["properties"].get("kind") == "edge"}
        for ft in data["features"]:
            if ft["properties"].get("kind") == "edge":
                o = by_id.get(ft["properties"]["id"])
                if o and o["geometry"]["coordinates"] == ft["geometry"]["coordinates"]:
                    ft["properties"]["length_m"] = o["properties"]["length_m"]
        be._write(data)
        return _far(data, [nid])


def edited_point_ids():
    with be._lock:
        if not os.path.exists(be.ORIGINAL):
            return []
        o = {f["properties"]["id"]: f["geometry"] for f in be._read(be.ORIGINAL)["features"]
             if f["properties"].get("kind") in ("node", "entrance")}
        return sorted(f["properties"]["id"] for f in be._read(be.FILE)["features"]
                      if f["properties"].get("kind") in ("node", "entrance") and o.get(f["properties"]["id"]) != f["geometry"])


def add_path(a, b):
    """Join two entrance / junction points with a new straight path (bend it afterwards if you like)."""
    with be._lock:
        data = be._read(be.FILE)
        na, nb = _point(data, a), _point(data, b)
        if a == b or na is None or nb is None:
            raise ValueError("Pick two different entrance / junction points.")
        for ft in data["features"]:
            p = ft["properties"]
            if p.get("kind") == "edge" and {p.get("from"), p.get("to")} == {a, b}:
                raise ValueError("These two points are already joined by a path.")
        ca, cb = list(na["geometry"]["coordinates"]), list(nb["geometry"]["coordinates"])
        if _dist(ca, cb) > MAX_NEW_PATH_M:
            raise ValueError(f"These points are more than {MAX_NEW_PATH_M} m apart.")
        nums = [int(f["properties"]["id"][1:]) for f in data["features"]
                if f["properties"].get("kind") == "edge" and re.fullmatch(r"W\d+", str(f["properties"].get("id")))]
        eid = "W%02d" % (max(nums, default=0) + 1)
        if not os.path.exists(be.ORIGINAL):
            shutil.copyfile(be.FILE, be.ORIGINAL)
        data["features"].append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": [ca, cb]},
                                 "properties": {"from": a, "to": b, "kind": "edge", "id": eid, "accessible": True, "length_m": length_m([ca, cb])}})
        be._write(data)
        return eid


# ---------------------------------------------------------------- new points and paths: ids and attributes are made automatically
MAX_DRAW_M = 300
MAX_ENT_FROM_BUILDING_M = 15


def _next_id(data, prefix):
    feats = list(data["features"])
    if os.path.exists(be.ORIGINAL):                       # ids of deleted original paths / points are never given out again
        feats += be._read(be.ORIGINAL)["features"]
    nums = [int(m.group(1)) for f in feats for m in [re.fullmatch(prefix + r"(\d+)", str(f["properties"].get("id")))] if m]
    return "%s%02d" % (prefix, max(nums, default=0) + 1)


def _seg_dist(p, a, b):
    (px, py), (ax, ay), (bx, by) = _xy(p), _xy(a), _xy(b)
    dx, dy = bx - ax, by - ay
    t = 0 if dx == dy == 0 else max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - ax - t * dx, py - ay - t * dy)


def _nearest_building(data, pt):
    best, bd = None, 1e18
    for f in data["features"]:
        if f["properties"].get("kind") != "building":
            continue
        ring = be.ring_of(f["geometry"])
        d = min(_seg_dist(pt, a, b) for a, b in zip(ring, ring[1:]))
        if d < bd:
            best, bd = f, d
    return best, bd


def _num_pair(p):
    if (not isinstance(p, (list, tuple)) or len(p) < 2
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in p[:2])):
        raise ValueError("Bad coordinates.")
    return [float(p[0]), float(p[1])]


# ---------------------------------------------------------------- junctions ON existing paths, and merging junctions
SNAP_M = 4        # a click this close to an existing path puts the new junction ON that path (the path is split in two)
JOIN_M = 1.5      # a click this close to an existing entrance / junction uses that point instead of making a new one
MERGE_M = 2       # a junction dropped this close to another point is merged into it


def _nearest_on_edge(data, pt):
    """(meters, path feature, segment index, [lon, lat]) of the closest spot on any path, or None."""
    p = _xy(pt)
    best = None
    for f in data["features"]:
        if f["properties"].get("kind") != "edge":
            continue
        c = f["geometry"]["coordinates"]
        for i in range(len(c) - 1):
            a, b = _xy(c[i]), _xy(c[i + 1])
            dx, dy = b[0] - a[0], b[1] - a[1]
            t = 0 if dx == dy == 0 else max(0, min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy)))
            d = math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)
            if best is None or d < best[0]:
                best = (d, f, i, [c[i][0] + t * (c[i + 1][0] - c[i][0]), c[i][1] + t * (c[i + 1][1] - c[i][1])])
    return best


def _split_edge(data, ft, i, pt):
    """Cut one path in two at pt (on segment i) with a new junction. The first half keeps the old id, the second gets a
    new one, both keep 'accessible', and a construction notice on the path is copied to the second half."""
    p, c = ft["properties"], ft["geometry"]["coordinates"]
    c1 = [list(x) for x in c[:i + 1]] + [list(pt)]
    c2 = [list(pt)] + [list(x) for x in c[i + 1:]]
    nid, new_eid = _next_id(data, "N"), _next_id(data, "W")
    node = {"type": "Feature", "geometry": {"type": "Point", "coordinates": list(pt)},
            "properties": {"kind": "node", "name": "", "id": nid, "split": True}}
    second = {"type": "Feature", "geometry": {"type": "LineString", "coordinates": c2},
              "properties": dict(p, id=new_eid, **{"from": nid, "length_m": length_m(c2), "split": True})}
    old_eid = p["id"]
    p["to"], p["length_m"], p["split"] = nid, length_m(c1), True
    ft["geometry"]["coordinates"] = c1
    data["features"] += [node, second]
    note = closures.active().get(old_eid)
    if note:
        closures.set_closure(new_eid, note["status"], note.get("reason", ""), note.get("until", ""))
    return node


def _node_at(data, pt):
    """The entrance / junction to use for a clicked spot. Returns (feature, how, path id):
    how = 'joined' (an existing point was right there), 'split' (the spot was on a path, which was cut in two there)
    or 'new' (a free-standing junction was made)."""
    near = None
    for f in data["features"]:
        if f["properties"].get("kind") in ("node", "entrance"):
            d = _dist(pt, f["geometry"]["coordinates"])
            if d <= JOIN_M and (near is None or d < near[0]):
                near = (d, f)
    if near:
        return near[1], "joined", None
    hit = _nearest_on_edge(data, pt)
    if hit and hit[0] <= SNAP_M:
        _, ft, i, where = hit
        c = ft["geometry"]["coordinates"]
        for end, key in ((c[0], "from"), (c[-1], "to")):         # right at the end of a path: use that end's point
            if _dist(where, end) < 0.5:
                node = _point(data, ft["properties"][key])
                if node:
                    return node, "joined", None
        old = ft["properties"]["id"]
        return _split_edge(data, ft, i, where), "split", old
    nid = _next_id(data, "N")
    node = {"type": "Feature", "geometry": {"type": "Point", "coordinates": list(pt)}, "properties": {"kind": "node", "name": "", "id": nid}}
    data["features"].append(node)
    return node, "new", None


def _merge_target(data, nid, pt):
    """Another entrance / junction within MERGE_M of pt that the moved point should be merged with, or None.
    Two entrances are never merged."""
    me = _point(data, nid)
    best = None
    for f in data["features"]:
        p = f["properties"]
        if p.get("kind") not in ("node", "entrance") or p["id"] == nid:
            continue
        if me["properties"].get("kind") == "entrance" and p.get("kind") == "entrance":
            continue
        d = _dist(pt, f["geometry"]["coordinates"])
        if d <= MERGE_M and (best is None or d < best[0]):
            best = (d, f)
    return best[1] if best else None


def _merge(data, moved_id, other, pt):
    """Join two points into one: every path that ended at the removed junction now ends at the kept point.
    A junction is always the one removed (an entrance stays, because it belongs to its building)."""
    moved = _point(data, moved_id)
    drop, keep = (moved, other) if moved["properties"]["kind"] == "node" else (other, moved)
    did, kid = drop["properties"]["id"], keep["properties"]["id"]
    if keep is moved:
        _apply_point(data, kid, pt)
    kpos = list(keep["geometry"]["coordinates"])
    n = 0
    for f in data["features"]:
        p = f["properties"]
        if p.get("kind") != "edge":
            continue
        c, hit = f["geometry"]["coordinates"], False
        if p["from"] == did:
            p["from"], c[0], hit = kid, list(kpos), True
        if p["to"] == did:
            p["to"], c[-1], hit = kid, list(kpos), True
        if hit:
            p["length_m"] = length_m(c)
            n += 1
    gone, best = {id(drop)}, {}
    for f in data["features"]:
        p = f["properties"]
        if p.get("kind") != "edge":
            continue
        if p["from"] == p["to"]:                              # a path from the point to itself is useless
            gone.add(id(f))
            continue
        key = frozenset((p["from"], p["to"]))
        if key in best:                                       # two paths between the same two points: keep the shorter
            worse = f if f["properties"]["length_m"] >= best[key]["properties"]["length_m"] else best[key]
            gone.add(id(worse))
            best[key] = best[key] if worse is f else f
        else:
            best[key] = f
    data["features"] = [f for f in data["features"] if id(f) not in gone]
    extra = len(gone) - 1
    return (f"Junction {did} was merged into {kid}: {n} path(s) now meet at {kid}."
            + (f" {extra} duplicate or looping path(s) were removed." if extra else ""))


def add_point(kind, coord):
    """New junction (kind 'node') or entrance. The id is made here; an entrance is linked to the nearest building."""
    if kind not in ("node", "entrance"):
        raise ValueError("Unknown point type.")
    pt = _num_pair(coord)
    with be._lock:
        data = be._read(be.FILE)
        if kind == "node":                       # on an existing path: the path is split and the junction sits on it
            if not os.path.exists(be.ORIGINAL):
                shutil.copyfile(be.FILE, be.ORIGINAL)
            node, how, old = _node_at(data, pt)
            be._write(data)
            nid = node["properties"]["id"]
            if how == "split":
                return f"Junction {nid} was placed on path {old}, which is now split in two there. Other paths can connect to {nid}."
            if how == "joined":
                return f"{nid} is already here, so no new junction was needed."
            return f"Junction {nid} created."
        props = {"kind": kind, "name": "", "id": _next_id(data, "N" if kind == "node" else "E")}
        info = f"Junction {props['id']} created."
        if kind == "entrance":
            b, d = _nearest_building(data, pt)
            if b is None or d > MAX_ENT_FROM_BUILDING_M:
                raise ValueError(f"Place the entrance next to a building (within {MAX_ENT_FROM_BUILDING_M} m).")
            props.update(name="Entrance", building=b["properties"]["id"])
            info = f"Entrance {props['id']} created for {(b['properties'].get('name') or b['properties']['id']).strip()}. Now draw a path to it."
        if not os.path.exists(be.ORIGINAL):
            shutil.copyfile(be.FILE, be.ORIGINAL)
        data["features"].append({"type": "Feature", "geometry": {"type": "Point", "coordinates": pt}, "properties": props})
        be._write(data)
        return info


def draw_path(coords, start_id, end_id):
    """New path through the clicked points. An end that sits on an existing point joins it; an end on empty map
    gets a new junction. The path gets its own id, from / to, length and 'accessible' automatically."""
    if not isinstance(coords, list) or not 2 <= len(coords) <= MAX_POINTS:
        raise ValueError("A path needs at least 2 points.")
    pts = []
    for p in coords:
        q = _num_pair(p)
        if not pts or q != pts[-1]:
            pts.append(q)
    with be._lock:
        data = be._read(be.FILE)
        made, ends = [], []
        for idx, nid in ((0, start_id), (-1, end_id)):
            node = _point(data, nid) if nid else None
            if nid and node is None:
                raise ValueError("Unknown entrance or junction.")
            if node is None:
                node, how, old = _node_at(data, pts[idx])
                nid = node["properties"]["id"]
                if how == "new":
                    made.append(nid)
                elif how == "split":
                    made.append(f"{nid} (on path {old}, split in two)")
            pts[idx] = list(node["geometry"]["coordinates"])
            ends.append(nid)
        a, b = ends
        if a == b or len(pts) < 2:
            raise ValueError("A path must join two different points.")
        for ft in data["features"]:
            p = ft["properties"]
            if p.get("kind") == "edge" and {p.get("from"), p.get("to")} == {a, b}:
                raise ValueError("These two points are already joined by a path.")
        n = length_m(pts)
        if n < 1 or n > MAX_DRAW_M:
            raise ValueError(f"A path must be between 1 and {MAX_DRAW_M} m long.")
        eid = _next_id(data, "W")
        data["features"].append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": pts},
                                 "properties": {"from": a, "to": b, "kind": "edge", "id": eid, "accessible": True, "length_m": n}})
        if not os.path.exists(be.ORIGINAL):
            shutil.copyfile(be.FILE, be.ORIGINAL)
        be._write(data)
        return f"Path {eid} created: {a} to {b}, {n} m." + (f" New junction(s): {', '.join(made)}." if made else "")


# ---------------------------------------------------------------- DELETE a path or a junction (original or added)
def delete_path(eid):
    """Remove one walking path completely. Junctions / entrances it joined stay. Returns the removed id."""
    with be._lock:
        data = be._read(be.FILE)
        ft = _edge(data, eid)
        if ft is None:
            raise ValueError("Unknown path.")
        if not os.path.exists(be.ORIGINAL):
            shutil.copyfile(be.FILE, be.ORIGINAL)
        data["features"].remove(ft)
        be._write(data)
    return eid


def delete_point(nid):
    """Remove a junction or an entrance together with every path attached to it. A building must keep at least one
    entrance, so the last entrance of a building can not be deleted here (delete the building instead).
    Returns the removed path ids."""
    with be._lock:
        data = be._read(be.FILE)
        node = _point(data, nid)
        if node is None:
            raise ValueError("Unknown entrance or junction.")
        if node["properties"].get("kind") == "entrance":
            b = node["properties"].get("building")
            others = [f for f in data["features"] if f["properties"].get("kind") == "entrance"
                      and f["properties"].get("building") == b and f["properties"]["id"] != nid]
            if not others:
                raise ValueError("This is the last entrance of its building, and a building needs at least one. Delete the building instead, or add another entrance first.")
        mine = [f for f in data["features"] if f["properties"].get("kind") == "edge"
                and nid in (f["properties"].get("from"), f["properties"].get("to"))]
        if not os.path.exists(be.ORIGINAL):
            shutil.copyfile(be.FILE, be.ORIGINAL)
        gone = {id(node)} | {id(f) for f in mine}
        data["features"] = [f for f in data["features"] if id(f) not in gone]
        be._write(data)
    return [f["properties"]["id"] for f in mine]