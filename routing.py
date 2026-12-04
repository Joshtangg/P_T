"""Routing for CampusNav: reads campus.geojson and finds shortest walking routes."""
import json
import math
import networkx as nx

WALK_SPEED_M_PER_MIN = 84  # about 1.4 m/s
NEAR_M = 15                # a path is "near" a building if it is within 15 meters
EXTRA = {"low": 0.0, "medium": 0.15, "high": 0.6}   # extra walking cost near crowded places
SLOW_EXTRA = 2.0           # a "slow" (narrow / partly blocked) path counts as 3x as long


def _xy(lon, lat):
    """Longitude/latitude to meters (good enough for a small campus)."""
    return lon * 111320 * math.cos(math.radians(7.31)), lat * 110540


def _dist_point_segment(p, a, b):
    px, py = p; ax, ay = a; bx, by = b
    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


class CampusGraph:
    def __init__(self, path="campus.geojson"):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        self.buildings = {}   # id -> {"id", "name", "entrances": [ids]}
        self.points = {}      # node/entrance id -> [lon, lat]
        self.entrances = {}   # entrance id -> building id
        self.polygons = {}    # building id -> list of (x, y) meters
        self.graph = nx.Graph()

        for feat in data["features"]:
            p = feat["properties"]
            kind = p.get("kind")
            geom = feat["geometry"]
            if kind == "building":
                self.buildings[p["id"]] = {"id": p["id"], "name": p["name"].strip(), "entrances": []}
                ring = geom["coordinates"][0] if geom["type"] == "Polygon" else geom["coordinates"][0][0]
                self._rings = getattr(self, "_rings", {})
                self._rings[p["id"]] = ring
                self.polygons[p["id"]] = [_xy(c[0], c[1]) for c in ring]
            elif kind in ("node", "entrance"):
                self.points[p["id"]] = geom["coordinates"]
                if kind == "entrance":
                    self.entrances[p["id"]] = p.get("building")

        for eid, bid in self.entrances.items():
            if bid in self.buildings:
                self.buildings[bid]["entrances"].append(eid)

        for feat in data["features"]:
            p = feat["properties"]
            if p.get("kind") == "edge":
                self.graph.add_edge(
                    p["from"], p["to"],
                    length=p["length_m"],
                    accessible=p.get("accessible", True),
                    coords=feat["geometry"]["coordinates"],
                    start=p["from"],
                    id=p["id"],
                )

        self._find_nearby_buildings()

    def _find_nearby_buildings(self):
        """For every walkway, remember which buildings are within NEAR_M meters of it."""
        self.edge_near = {}
        for u, v, d in self.graph.edges(data=True):
            pts = [_xy(c[0], c[1]) for c in d["coords"]]
            samples = list(pts)
            for a, b in zip(pts, pts[1:]):
                samples.append(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2))
            near = set()
            for bid, poly in self.polygons.items():
                for pt in samples:
                    if any(_dist_point_segment(pt, poly[i], poly[(i + 1) % len(poly)]) <= NEAR_M
                           for i in range(len(poly))):
                        near.add(bid)
                        break
            self.edge_near[d["id"]] = near

    def crowd_penalties(self, levels, skip=()):
        """levels = {building_id: 'low'/'medium'/'high'}. Returns {edge_id: extra_cost}."""
        out = {}
        for eid, near in self.edge_near.items():
            extra = max([EXTRA.get(levels.get(b, "low"), 0) for b in near if b not in skip] or [0])
            if extra:
                out[eid] = extra
        return out

    # ---------- helpers ----------
    def places(self):
        """Buildings that can be reached (have at least one connected entrance)."""
        out = []
        for b in self.buildings.values():
            ok = [e for e in b["entrances"] if e in self.graph]
            if ok:
                out.append({"id": b["id"], "name": b["name"]})
        return sorted(out, key=lambda x: x["name"])

    def _view(self, accessible_only, closed=(), closed_nodes=()):
        """Graph used for routing: optionally without non-accessible paths, without paths closed by construction,
        and without the entrances of closed buildings (nobody can walk through a building under construction)."""
        g = self.graph
        if accessible_only or closed or closed_nodes:
            g = nx.Graph((u, v, d) for u, v, d in g.edges(data=True)
                         if (d["accessible"] or not accessible_only) and d["id"] not in closed
                         and u not in closed_nodes and v not in closed_nodes)
        return g

    @staticmethod
    def _search(g, starts, ends, wfunc):
        """Cheapest (cost, path) over every start/end entrance pair, or None."""
        best = None
        for s in starts:
            for e in ends:
                try:
                    cost, path = nx.single_source_dijkstra(g, s, e, weight=wfunc)
                except (nx.NetworkXNoPath, nx.NodeNotFound):
                    continue
                if best is None or cost < best[0]:
                    best = (cost, path)
        return best

    def edge_ids(self):
        return {d["id"] for _, _, d in self.graph.edges(data=True)}

    def building_ids(self):
        return set(self.buildings)

    def building_geometry(self, building_id):
        """[[lon, lat], ...] outline of one building, or None."""
        return self._rings.get(building_id)

    def edge_geometry(self, edge_id):
        """[[lon, lat], ...] of one path, or None."""
        for _, _, d in self.graph.edges(data=True):
            if d["id"] == edge_id:
                return d["coords"]
        return None

    def route(self, from_building, to_building, accessible_only=False, crowd=None, closures=None):
        """closures = {edge_id: {"status": "closed" | "slow", "reason": "..."}} (construction notices).
        A closed path is never used. A slow path (narrow / partly blocked) is used only when it saves a lot."""
        if from_building not in self.buildings or to_building not in self.buildings:
            return {"error": "Unknown place"}
        if from_building == to_building:
            return {"error": "Start and destination are the same"}
        closures = closures or {}
        for b in (from_building, to_building):          # a building under construction can not be a start or a destination
            c = closures.get(b)
            if c and c["status"] == "closed":
                why = c.get("reason") or "construction"
                return {"error": f"{self.buildings[b]['name']} is closed ({why}).", "building_closed": b}
        closed = {e for e, c in closures.items() if c["status"] == "closed" and e not in self.buildings}
        slow = {e for e, c in closures.items() if c["status"] == "slow" and e not in self.buildings}

        # entrances of closed buildings can not be walked through either (some entrances are junctions of several paths)
        closed_nodes = {e for b, c in closures.items() if b in self.buildings and c["status"] == "closed"
                        for e in self.buildings[b]["entrances"]}
        node_reason = {e: closures[b].get("reason") or "construction" for b, c in closures.items()
                       if b in self.buildings and c["status"] == "closed" for e in self.buildings[b]["entrances"]}

        g0 = self._view(accessible_only)                     # the campus as if nothing was under construction
        starts0 = [e for e in self.buildings[from_building]["entrances"] if e in g0]
        ends0 = [e for e in self.buildings[to_building]["entrances"] if e in g0]
        if not starts0 or not ends0:
            return {"error": "No connected entrance for one of the places"}

        g = self._view(accessible_only, closed, closed_nodes)
        starts = [e for e in starts0 if e in g]
        ends = [e for e in ends0 if e in g]

        def slow_cost(d):
            return d["length"] * (1 + (SLOW_EXTRA if d["id"] in slow else 0))

        def weight(u, v, d):
            return slow_cost(d) * (1 + (crowd or {}).get(d["id"], 0))

        best = self._search(g, starts, ends, weight) if starts and ends else None
        if best is None:
            if (closed or closed_nodes) and self._search(g0, starts0, ends0, lambda u, v, d: d["length"]):
                return {"error": "Construction: every walkable path to this place is closed right now.",
                        "closure_blocked": True}
            return {"error": "No walkable route found"}
        result = self._describe(best[1], from_building, to_building)

        if crowd is not None:
            plain = self._search(g, starts, ends, lambda u, v, d: slow_cost(d))
            result["avoid_crowd"] = True
            result["changed"] = plain[1] != best[1]
            if result["changed"]:
                other = self._describe(plain[1], from_building, to_building)
                result["normal_coordinates"] = other["coordinates"]
                result["normal_distance_m"] = other["distance_m"]

        warn = [c for b in (from_building, to_building) for c in [closures.get(b)] if c]
        if warn:      # partly closed building (renovation): still reachable, but tell the person
            result["building_notices"] = [{"building": self.buildings[b]["name"], "reason": closures[b].get("reason") or "construction"}
                                          for b in (from_building, to_building) if b in closures]
        if closures:   # did construction change the route? (compare with the route when nothing is closed)
            base = self._search(g0, starts0, ends0, lambda u, v, d: d["length"])
            used = [self.graph[a][b]["id"] for a, b in zip(base[1], base[1][1:])]
            reasons = {closures[e].get("reason") or "construction" for e in used if e in closures}
            reasons |= {node_reason[n] for n in base[1] if n in node_reason}      # base route went through a closed building
            if reasons and base[1] != best[1]:
                result["closure_detour"] = {
                    "extra_m": result["distance_m"] - self._describe(base[1], from_building, to_building)["distance_m"],
                    "reasons": sorted(reasons)}
        return result

    def _describe(self, path, fb, tb):
        coords, total, steps = [], 0.0, []
        for a, b in zip(path, path[1:]):
            d = self.graph[a][b]
            seg = d["coords"] if d["start"] == a else d["coords"][::-1]
            coords.extend(seg if not coords else seg[1:])
            total += d["length"]
            steps.append({"from": a, "to": b, "meters": round(d["length"])})
        return {
            "from": self.buildings[fb]["name"],
            "to": self.buildings[tb]["name"],
            "entrance_start": path[0],
            "entrance_end": path[-1],
            "distance_m": round(total),
            "minutes": max(1, round(total / WALK_SPEED_M_PER_MIN)),
            "path": path,
            "coordinates": coords,   # [lon, lat] pairs
            "steps": steps,
        }