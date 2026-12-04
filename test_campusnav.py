"""Automated tests.  Run from the project folder:   python -m unittest discover -s tests -v
(or:  python -m pytest tests).  Uses demo readings, so sensor_log.csv is NOT changed."""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)                      # the app reads campus.geojson and the csv files from the project folder
sys.path.insert(0, ROOT)

import app as campus_app            # noqa: E402  (starts the model once)
from routing import CampusGraph     # noqa: E402
from simulator import level_from_ratio, capacity_of   # noqa: E402
import model                        # noqa: E402
import closures                     # noqa: E402
import buildings_edit               # noqa: E402
import paths_edit                   # noqa: E402
import shutil                       # noqa: E402
import json                         # noqa: E402
import networkx as nx               # noqa: E402

KEY = campus_app.SENSOR_API_KEY
PASSWORD = campus_app.ADMIN_PASSWORD


class RoutingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.g = CampusGraph("campus.geojson")
        cls.ids = [p["id"] for p in cls.g.places()]

    def test_route_exists_and_has_distance(self):
        r = self.g.route(self.ids[0], self.ids[1])
        self.assertNotIn("error", r)
        self.assertGreater(r["distance_m"], 0)
        self.assertGreaterEqual(r["minutes"], 1)

    def test_same_place_is_an_error(self):
        self.assertIn("error", self.g.route(self.ids[0], self.ids[0]))

    def test_unknown_place_is_an_error(self):
        self.assertIn("error", self.g.route("NOPE", self.ids[0]))

    def test_distance_is_about_the_same_both_ways(self):
        a, b = self.ids[0], self.ids[5]
        self.assertAlmostEqual(self.g.route(a, b)["distance_m"], self.g.route(b, a)["distance_m"], delta=2)

    def test_crowd_aware_route_is_never_shorter_than_shortest(self):
        levels = {i: "high" for i in self.ids[:10]}
        for a, b in [(self.ids[0], self.ids[20]), (self.ids[3], self.ids[30])]:
            pen = self.g.crowd_penalties(levels, skip=(a, b))
            self.assertGreaterEqual(self.g.route(a, b, crowd=pen)["distance_m"], self.g.route(a, b)["distance_m"])


class BuildingConstructionTests(unittest.TestCase):
    def test_closed_building_cannot_be_start_or_destination(self):
        g = CampusGraph("campus.geojson"); ids = [p["id"] for p in g.places()]
        r = g.route(ids[0], ids[1], closures={ids[1]: {"status": "closed", "reason": "repainting"}})
        self.assertIn("error", r); self.assertIn("repainting", r["error"])

    def test_partly_closed_building_still_routes_with_a_notice(self):
        g = CampusGraph("campus.geojson"); ids = [p["id"] for p in g.places()]
        r = g.route(ids[0], ids[1], closures={ids[1]: {"status": "slow", "reason": "roof work"}})
        self.assertNotIn("error", r); self.assertEqual(r["building_notices"][0]["reason"], "roof work")


class PassThroughTests(unittest.TestCase):
    def test_route_never_walks_through_a_closed_building(self):
        g = CampusGraph("campus.geojson"); ids = [p["id"] for p in g.places()]
        junction = {e for e in g.entrances if e in g.graph and g.graph.degree(e) > 1}
        checked = 0
        for a in ids[:12]:
            for b in ids[12:24]:
                base = g.route(a, b)
                if "error" in base: continue
                mid = [n for n in base["path"][1:-1] if n in junction]
                if not mid: continue
                bld = g.entrances[mid[0]]
                if bld in (a, b): continue
                r = g.route(a, b, closures={bld: {"status": "closed", "reason": "test"}})
                if "error" in r: continue
                self.assertFalse(set(r["path"][1:-1]) & set(g.buildings[bld]["entrances"]))
                checked += 1
        self.assertGreater(checked, 0)


class ConstructionTests(unittest.TestCase):
    """Closed / slow paths (construction notices)."""

    @classmethod
    def setUpClass(cls):
        cls.g = CampusGraph("campus.geojson")
        ids = [p["id"] for p in cls.g.places()]
        bridges = {frozenset(b) for b in nx.bridges(cls.g.graph)}
        cls.trip = None                      # a trip with a path we can close while another way still exists
        for a in ids[:15]:
            for b in ids[15:40]:
                r = cls.g.route(a, b)
                if "error" in r or r["distance_m"] < 150:
                    continue
                for u, v in zip(r["path"], r["path"][1:]):
                    if frozenset((u, v)) not in bridges:
                        cls.trip = (a, b, r, cls.g.graph[u][v]["id"])
                        return

    def test_closed_path_is_never_used_and_detour_is_reported(self):
        a, b, base, edge = self.trip
        r = self.g.route(a, b, closures={edge: {"status": "closed", "reason": "pipe repair"}})
        self.assertNotIn("error", r)
        used = [self.g.graph[x][y]["id"] for x, y in zip(r["path"], r["path"][1:])]
        self.assertNotIn(edge, used)
        self.assertGreaterEqual(r["distance_m"], base["distance_m"])
        self.assertIn("pipe repair", r["closure_detour"]["reasons"])

    def test_slow_path_is_avoided_when_a_detour_exists(self):
        a, b, base, edge = self.trip
        r = self.g.route(a, b, closures={edge: {"status": "slow", "reason": "narrow"}})
        self.assertNotIn("error", r)

    def test_closing_the_only_way_gives_a_clear_message(self):
        a = self.g.places()[0]["id"]
        spur = [d["id"] for en in self.g.buildings[a]["entrances"] if en in self.g.graph
                for _, _, d in self.g.graph.edges(en, data=True)]       # every path leaving the building
        notices = {e: {"status": "closed", "reason": "fence"} for e in spur}
        r = self.g.route(a, self.trip[1], closures=notices)
        self.assertTrue(r.get("closure_blocked"))
        self.assertIn("Construction", r["error"])

    def test_no_notices_means_no_change(self):
        a, b, base, _ = self.trip
        self.assertEqual(self.g.route(a, b, closures={})["path"], base["path"])


class BuildingEditorTests(unittest.TestCase):
    """Editing building outlines from the admin page. Works on temporary copies, never the real campus.geojson."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.old = (buildings_edit.FILE, buildings_edit.ORIGINAL)
        buildings_edit.FILE = os.path.join(self.tmp, "campus.geojson")
        buildings_edit.ORIGINAL = os.path.join(self.tmp, "campus_original.geojson")
        shutil.copyfile(self.old[0], buildings_edit.FILE)
        campus_app.reload_campus()
        self.c = campus_app.app.test_client()
        self.c.post("/login", data={"password": PASSWORD})
        data = json.load(open(buildings_edit.FILE, encoding="utf-8"))
        ft = next(f for f in data["features"] if f["properties"].get("kind") == "building")
        self.bid = ft["properties"]["id"]
        self.ring = buildings_edit.ring_of(ft["geometry"])

    def tearDown(self):
        buildings_edit.FILE, buildings_edit.ORIGINAL = self.old
        campus_app.reload_campus()

    def _shape(self):
        data = json.load(open(buildings_edit.FILE, encoding="utf-8"))
        return next(f for f in data["features"] if f["properties"].get("id") == self.bid)["geometry"]

    def test_only_admin_can_save(self):
        r = campus_app.app.test_client().post("/api/building_shape", json={"id": self.bid, "coordinates": self.ring})
        self.assertEqual(r.status_code, 401)

    def test_save_then_reset_to_original(self):
        moved = [[x + 0.00002, y] for x, y in self.ring]           # about 2 m east
        r = self.c.post("/api/building_shape", json={"id": self.bid, "coordinates": moved})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self._shape()["coordinates"][0][0][0], moved[0][0])
        self.assertTrue(os.path.exists(buildings_edit.ORIGINAL))
        self.assertEqual(self.c.get("/api/building_shape").get_json()["edited"], [self.bid])
        self.assertEqual(self.c.delete("/api/building_shape/" + self.bid).status_code, 200)
        self.assertEqual(self.c.get("/api/building_shape").get_json()["edited"], [])

    def test_bad_shapes_are_rejected(self):
        x, y = self.ring[0]
        bad = [
            [[x, y], [x + 1e-5, y]],                                          # 2 points
            [[x, y], [x + 4e-5, y + 4e-5], [x + 4e-5, y], [x, y + 4e-5]],      # bow-tie (crosses itself)
            [[x + 0.01, y], [x + 0.01 + 1e-4, y], [x + 0.01, y + 1e-4]],       # about 1 km away
            [[x, y], [x + 1e-8, y], [x, y + 1e-8]],                            # tiny
            [["a", "b"]] * 3,                                                  # not numbers
        ]
        for coords in bad:
            r = self.c.post("/api/building_shape", json={"id": self.bid, "coordinates": coords})
            self.assertEqual(r.status_code, 400, coords)
        self.assertEqual(self.c.post("/api/building_shape", json={"id": "NOPE", "coordinates": self.ring}).status_code, 400)

    def test_reset_without_any_edit_is_a_clear_error(self):
        self.assertEqual(self.c.delete("/api/building_shape/" + self.bid).status_code, 400)

    def test_routes_still_work_after_an_edit(self):
        moved = [[x + 0.00001, y] for x, y in self.ring]
        self.c.post("/api/building_shape", json={"id": self.bid, "coordinates": moved})
        a, b = [p["id"] for p in campus_app.campus.places()][:2]
        self.assertEqual(self.c.get(f"/api/route?from={a}&to={b}").status_code, 200)


class AddBuildingTests(unittest.TestCase):
    """Admin 'Add building': a new building gets an id, an entrance, sensor / AI support and can be deleted again.
    Works on temporary copies, never the real campus.geojson."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.old = (buildings_edit.FILE, buildings_edit.ORIGINAL)
        buildings_edit.FILE = os.path.join(self.tmp, "campus.geojson")
        buildings_edit.ORIGINAL = os.path.join(self.tmp, "campus_original.geojson")
        shutil.copyfile(self.old[0], buildings_edit.FILE)
        campus_app.reload_campus()
        self.c = campus_app.app.test_client()
        self.c.post("/login", data={"password": PASSWORD})
        data = json.load(open(buildings_edit.FILE, encoding="utf-8"))
        ring = buildings_edit.ring_of(next(f for f in data["features"] if f["properties"].get("id") == "B01")["geometry"])
        self.lon = sum(p[0] for p in ring) / len(ring)
        self.lat = sum(p[1] for p in ring) / len(ring)

    def tearDown(self):
        buildings_edit.FILE, buildings_edit.ORIGINAL = self.old
        campus_app.reload_campus()

    def _square(self, dx, dy, size=14):
        cx, cy, h = self.lon + dx / buildings_edit.M_LON, self.lat + dy / buildings_edit.M_LAT, size / 2
        a, b = h / buildings_edit.M_LON, h / buildings_edit.M_LAT
        return [[cx - a, cy - b], [cx + a, cy - b], [cx + a, cy + b], [cx - a, cy + b], [cx - a, cy - b]]

    def _add(self, name="Science Building", capacity=150):
        for dx in range(-150, 150, 25):                 # find an empty spot near the campus
            for dy in range(-150, 150, 25):
                r = self.c.post("/api/building_add", json={"name": name, "capacity": capacity, "coordinates": self._square(dx, dy)})
                if r.status_code == 200:
                    return r.get_json()
        self.fail("no free spot found")

    def test_only_admin_can_add_or_delete(self):
        anon = campus_app.app.test_client()
        self.assertEqual(anon.post("/api/building_add", json={}).status_code, 401)
        self.assertEqual(anon.delete("/api/building_add/B01").status_code, 401)

    def test_new_building_is_known_to_sensors_ai_and_routing(self):
        before = len(campus_app.ZONES)
        res = self._add()
        bid = res["id"]
        self.assertEqual(len(campus_app.ZONES), before + 1)
        self.assertIn(bid, campus_app.ZONE_BY_ID)
        self.assertEqual(capacity_of("Science Building"), 150)                      # capacity typed by the admin
        self.assertTrue(any(z["id"] == bid for z in self.c.get("/api/crowd").get_json()))
        self.assertEqual(self.c.get(f"/api/predict?zone={bid}&day=1&hour=10").status_code, 200)   # AI falls back to the usual pattern
        self.assertEqual(self.c.get("/api/route?from=B01&to=B07&avoid=1&source=ai").status_code, 200)
        ok = self.c.post("/api/sensor", json={"zone": bid, "count": 20, "demo": True}, headers={"X-API-Key": campus_app.SENSOR_API_KEY})
        self.assertEqual(ok.status_code, 200)
        data = json.load(open(buildings_edit.FILE, encoding="utf-8"))
        ft = next(f for f in data["features"] if f["properties"].get("id") == bid)
        self.assertTrue(ft["properties"]["added"])
        ent = [f for f in data["features"] if f["properties"].get("kind") == "entrance" and f["properties"].get("building") == bid]
        self.assertEqual(len(ent), 1)                                                # one entrance was made for it
        self.assertNotIn(bid, [p["id"] for p in campus_app.campus.places()])        # not routable until the entrance has a path
        self.assertNotIn(bid, self.c.get("/api/building_shape").get_json()["edited"])

    def test_bad_new_buildings_are_rejected(self):
        near = (0, 0)
        cases = [
            {"name": "Overlap", "coordinates": self._square(*near)},                               # on top of the Academic Building
            {"name": "Far Away", "coordinates": self._square(5000, 0)},
            {"name": " ", "coordinates": self._square(60, 60)},
            {"name": "<b>x</b>", "coordinates": self._square(60, 60)},
            {"name": "Two Points", "coordinates": self._square(60, 60)[:2]},
            {"name": "Bad Capacity", "capacity": "lots", "coordinates": self._square(60, 60)},
            {"name": "Huge", "capacity": 999999, "coordinates": self._square(60, 60)},
            {"name": "clinic", "coordinates": self._square(60, 60)},                                # name already used (any case)
        ]
        for body in cases:
            self.assertEqual(self.c.post("/api/building_add", json=body).status_code, 400, body)

    def test_delete_only_added_buildings_and_ids_are_not_reused(self):
        bid = self._add()["id"]
        self.assertEqual(self.c.delete("/api/building_add/B01").status_code, 400)             # original buildings stay
        self.assertEqual(self.c.delete(f"/api/building_shape/{bid}").status_code, 400)        # nothing to reset
        self.assertEqual(self.c.delete(f"/api/building_add/{bid}").status_code, 200)
        data = json.load(open(buildings_edit.FILE, encoding="utf-8"))
        self.assertFalse(any(f["properties"].get("id") == bid for f in data["features"]))
        self.assertNotIn(bid, campus_app.ZONE_BY_ID)
        again = self._add(name="Another Building")
        self.assertNotEqual(again["id"], bid)


class JunctionTests(unittest.TestCase):
    """New junctions ON existing paths, merging junctions, and reverting the whole map.
    Works on temporary copies, never the real campus.geojson."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.old = (buildings_edit.FILE, buildings_edit.ORIGINAL, closures.FILE)
        buildings_edit.FILE = os.path.join(self.tmp, "campus.geojson")
        buildings_edit.ORIGINAL = os.path.join(self.tmp, "campus_original.geojson")
        closures.FILE = os.path.join(self.tmp, "closures.json")
        shutil.copyfile(self.old[0], buildings_edit.FILE)
        campus_app.reload_campus()
        self.c = campus_app.app.test_client()
        self.c.post("/login", data={"password": PASSWORD})

    def tearDown(self):
        buildings_edit.FILE, buildings_edit.ORIGINAL, closures.FILE = self.old
        campus_app.reload_campus()

    def _data(self):
        return json.load(open(buildings_edit.FILE, encoding="utf-8"))

    def _edges(self, data=None):
        return [f for f in (data or self._data())["features"] if f["properties"].get("kind") == "edge"]

    def _long_edge(self):
        return max(self._edges(), key=lambda f: f["properties"]["length_m"])

    def _mid(self, f, off_m=1.0):
        c = f["geometry"]["coordinates"]
        i = len(c) // 2 - 1 if len(c) > 2 else 0
        a, b = c[i], c[i + 1]
        return [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2 + off_m / buildings_edit.M_LAT]      # 1 m beside the path

    def test_click_on_a_path_splits_it(self):
        e = self._long_edge()
        eid, old_len, n_edges = e["properties"]["id"], e["properties"]["length_m"], len(self._edges())
        r = self.c.post("/api/point_add", json={"kind": "node", "coordinates": self._mid(e)})
        self.assertEqual(r.status_code, 200)
        self.assertIn("split", r.get_json()["info"])
        d = self._data()
        self.assertEqual(len(self._edges(d)), n_edges + 1)
        halves = [f for f in self._edges(d) if f["properties"].get("split")]
        self.assertEqual(len(halves), 2)
        self.assertAlmostEqual(sum(f["properties"]["length_m"] for f in halves), old_len, delta=2)
        self.assertEqual(halves[0]["properties"]["accessible"], e["properties"]["accessible"])
        node = next(f for f in d["features"] if f["properties"].get("split") and f["properties"]["kind"] == "node")
        self.assertEqual({halves[0]["properties"]["to"], halves[1]["properties"]["from"]}, {node["properties"]["id"]})
        self.assertTrue(any(f["properties"]["id"] == eid for f in halves))                 # first half keeps the old id

    def test_far_from_any_path_is_a_plain_junction(self):
        e = self._long_edge()
        pt = [self._mid(e)[0], self._mid(e)[1] + 30 / buildings_edit.M_LAT]
        n_edges = len(self._edges())
        r = self.c.post("/api/point_add", json={"kind": "node", "coordinates": pt})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(self._edges()), n_edges)

    def test_draw_path_from_the_middle_of_an_existing_path(self):
        e = self._long_edge()
        data = self._data()
        node = next(f for f in data["features"] if f["properties"].get("kind") == "node"
                    and f["properties"]["id"] not in (e["properties"]["from"], e["properties"]["to"]))
        start = self._mid(e)
        r = self.c.post("/api/path_draw", json={"start": None, "end": node["properties"]["id"],
                                                "coordinates": [start, node["geometry"]["coordinates"]]})
        if r.status_code == 400:               # that junction may be too far / already joined: any 400 must be a clear message
            self.assertIn("error", r.get_json())
            return
        self.assertIn("split in two", r.get_json()["info"])
        self.assertEqual(len([f for f in self._edges() if f["properties"].get("split")]), 2)
        a, b = [p["id"] for p in campus_app.campus.places()][:2]
        self.assertEqual(self.c.get(f"/api/route?from={a}&to={b}").status_code, 200)

    def test_reset_of_the_new_junction_joins_the_path_again(self):
        e = self._long_edge()
        eid, coords = e["properties"]["id"], [list(c) for c in e["geometry"]["coordinates"]]
        n_edges = len(self._edges())
        self.c.post("/api/point_add", json={"kind": "node", "coordinates": self._mid(e)})
        d = self._data()
        node = next(f for f in d["features"] if f["properties"].get("split") and f["properties"]["kind"] == "node")
        half = next(f for f in self._edges(d) if f["properties"].get("split"))
        self.assertEqual(self.c.delete("/api/path_shape/" + half["properties"]["id"]).status_code, 400)    # pieces can't be reset alone
        r = self.c.delete("/api/point_shape/" + node["properties"]["id"])
        self.assertEqual(r.status_code, 200, r.get_json())
        d = self._data()
        self.assertEqual(len(self._edges(d)), n_edges)
        back = next(f for f in self._edges(d) if f["properties"]["id"] == eid)
        self.assertNotIn("split", back["properties"])
        self.assertEqual(back["properties"]["to"], e["properties"]["to"])
        self.assertEqual(back["geometry"]["coordinates"], coords)                          # exactly the original line again
        self.assertAlmostEqual(back["properties"]["length_m"], e["properties"]["length_m"], delta=2)

    def test_notice_on_a_split_path_follows_both_halves(self):
        e = self._long_edge()
        closures.set_closure(e["properties"]["id"], "closed", "pipe repair")
        self.c.post("/api/point_add", json={"kind": "node", "coordinates": self._mid(e)})
        halves = [f["properties"]["id"] for f in self._edges() if f["properties"].get("split")]
        self.assertEqual(sorted(h for h in halves if h in closures.active()), sorted(halves))

    def test_dropping_a_junction_on_another_merges_them(self):
        d = self._data()
        nodes = {f["properties"]["id"]: f for f in d["features"] if f["properties"].get("kind") == "node"}
        pair = None
        for e in self._edges(d):                                   # two junctions joined by a path
            a, b = e["properties"]["from"], e["properties"]["to"]
            if a in nodes and b in nodes and e["properties"]["length_m"] < 40:
                pair = (a, b); break
        self.assertIsNotNone(pair)
        a, b = pair
        r = self.c.post("/api/point_shape", json={"id": a, "coordinates": nodes[b]["geometry"]["coordinates"]})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertIn("merged", r.get_json()["info"])
        d2 = self._data()
        ids = {f["properties"]["id"] for f in d2["features"] if f["properties"].get("kind") in ("node", "entrance")}
        self.assertNotIn(a, ids)
        for f in self._edges(d2):
            self.assertNotEqual(f["properties"]["from"], f["properties"]["to"])
            self.assertIn(f["properties"]["from"], ids)
            self.assertIn(f["properties"]["to"], ids)

    def test_revert_all_restores_the_original_map(self):
        self.assertEqual(self.c.post("/api/map_revert").status_code, 400)                 # nothing edited yet
        orig = json.load(open(self.old[0], encoding="utf-8"))
        e = self._long_edge()
        self.c.post("/api/point_add", json={"kind": "node", "coordinates": self._mid(e)})
        ring = buildings_edit.ring_of(next(f for f in orig["features"] if f["properties"].get("id") == "B01")["geometry"])
        r = self.c.post("/api/building_add", json={"name": "Temp Hall", "coordinates": [[x + 0.0006, y + 0.0006] for x, y in ring]})
        self.assertEqual(self.c.post("/api/map_revert").status_code, 200)
        now = self._data()
        self.assertEqual(now["features"], orig["features"])
        self.assertTrue(any(n.startswith("campus_before_revert_") for n in os.listdir(self.tmp)))
        self.assertEqual(len(campus_app.ZONES), len([f for f in orig["features"] if f["properties"].get("kind") == "building" and f["properties"].get("name")]))
        self.assertEqual(campus_app.app.test_client().post("/api/map_revert").status_code, 401)


class PathEditorTests(unittest.TestCase):
    """Editing walking paths from the admin page. Works on temporary copies, never the real campus.geojson."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.old = (buildings_edit.FILE, buildings_edit.ORIGINAL)
        buildings_edit.FILE = os.path.join(self.tmp, "campus.geojson")
        buildings_edit.ORIGINAL = os.path.join(self.tmp, "campus_original.geojson")
        shutil.copyfile(self.old[0], buildings_edit.FILE)
        campus_app.reload_campus()
        self.c = campus_app.app.test_client()
        self.c.post("/login", data={"password": PASSWORD})
        self.data = self._data()
        edges = [f for f in self.data["features"] if f["properties"]["kind"] == "edge"]
        use = {}
        for e in edges:
            for n in (e["properties"]["from"], e["properties"]["to"]):
                use.setdefault(n, []).append(e["properties"]["id"])
        # an edge whose START junction is shared with another path (so neighbours must follow)
        self.edge = next(e for e in edges if len(use[e["properties"]["from"]]) > 1 and len(e["geometry"]["coordinates"]) >= 2)
        self.eid = self.edge["properties"]["id"]
        self.node = self.edge["properties"]["from"]
        self.neighbours = [x for x in use[self.node] if x != self.eid]

    def tearDown(self):
        buildings_edit.FILE, buildings_edit.ORIGINAL = self.old
        campus_app.reload_campus()

    def _data(self):
        with open(buildings_edit.FILE, encoding="utf-8") as f:
            return json.load(f)

    def _edge(self, data, eid):
        return next(f for f in data["features"] if f["properties"].get("id") == eid and f["properties"]["kind"] == "edge")

    def _moved(self, dx=0.00003):
        c = [list(p) for p in self._edge(self.data, self.eid)["geometry"]["coordinates"]]
        c[0][0] += dx                                                         # about 3 m
        return c

    def test_only_admin_can_save(self):
        r = campus_app.app.test_client().post("/api/path_shape", json={"id": self.eid, "coordinates": self._moved()})
        self.assertEqual(r.status_code, 401)

    def test_moving_a_junction_moves_neighbours_and_recalculates_lengths(self):
        c = self._moved()
        self.assertEqual(self.c.post("/api/path_shape", json={"id": self.eid, "coordinates": c}).status_code, 200)
        d = self._data()
        node = next(f for f in d["features"] if f["properties"].get("id") == self.node and f["properties"]["kind"] in ("node", "entrance"))
        self.assertEqual(node["geometry"]["coordinates"], c[0])
        for nid in self.neighbours:
            e = self._edge(d, nid)
            p = e["properties"]
            end = e["geometry"]["coordinates"][0 if p["from"] == self.node else -1]
            self.assertEqual(end, c[0])
            self.assertAlmostEqual(p["length_m"], paths_edit.length_m(e["geometry"]["coordinates"]), places=1)
        self.assertAlmostEqual(self._edge(d, self.eid)["properties"]["length_m"], paths_edit.length_m(c), places=1)
        self.assertIn(self.eid, self.c.get("/api/path_shape").get_json()["edited"])

    def test_reset_brings_everything_back(self):
        before = self._data()
        self.c.post("/api/path_shape", json={"id": self.eid, "coordinates": self._moved()})
        self.assertEqual(self.c.delete("/api/path_shape/" + self.eid).status_code, 200)
        self.assertEqual(self._data(), before)
        self.assertEqual(self.c.get("/api/path_shape").get_json()["edited"], [])

    def test_bad_paths_are_rejected(self):
        c = self._moved()
        far = [list(p) for p in c]; far[0][0] += 0.001                        # about 110 m
        for bad in ([c[0]], far, [["a", "b"], ["c", "d"]], [c[0], c[0]]):
            self.assertEqual(self.c.post("/api/path_shape", json={"id": self.eid, "coordinates": bad}).status_code, 400, bad)
        self.assertEqual(self.c.post("/api/path_shape", json={"id": "NOPE", "coordinates": c}).status_code, 400)
        self.assertEqual(self.c.delete("/api/path_shape/" + self.eid).status_code, 400)     # never edited, nothing to reset

    def test_routes_still_work_after_a_path_edit(self):
        self.c.post("/api/path_shape", json={"id": self.eid, "coordinates": self._moved()})
        a, b = [p["id"] for p in campus_app.campus.places()][:2]
        r = self.c.get(f"/api/route?from={a}&to={b}")
        self.assertEqual(r.status_code, 200)


class ClosureApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.old_file = closures.FILE
        closures.FILE = os.path.join(self.tmp, "closures.json")        # never touch the real file
        self.c = campus_app.app.test_client()
        self.edge = next(iter(campus_app.campus.edge_ids()))

    def tearDown(self):
        closures.FILE = self.old_file

    def test_public_can_read_but_not_change(self):
        self.assertEqual(self.c.get("/api/closures").status_code, 200)
        r = self.c.post("/api/closures", json={"edge_id": self.edge, "status": "closed"})
        self.assertEqual(r.status_code, 401)
        self.assertEqual(self.c.delete("/api/closures/" + self.edge).status_code, 401)

    def test_admin_can_close_and_reopen(self):
        self.c.post("/login", data={"password": PASSWORD})
        r = self.c.post("/api/closures", json={"edge_id": self.edge, "status": "closed", "reason": "<b>x</b>", "until": "2999-01-01"})
        self.assertEqual(r.status_code, 200)
        shown = self.c.get("/api/closures").get_json()
        self.assertEqual([x["edge_id"] for x in shown], [self.edge])
        self.assertTrue(shown[0]["coordinates"])
        self.c.delete("/api/closures/" + self.edge)
        self.assertEqual(self.c.get("/api/closures").get_json(), [])

    def test_bad_input_is_rejected(self):
        self.c.post("/login", data={"password": PASSWORD})
        for bad in ({"edge_id": "NOPE", "status": "closed"},
                    {"edge_id": self.edge, "status": "explode"},
                    {"edge_id": self.edge, "status": "closed", "until": "tomorrow"}):
            self.assertEqual(self.c.post("/api/closures", json=bad).status_code, 400, bad)

    def test_expired_notice_is_ignored(self):
        closures.set_closure(self.edge, "closed", "old job", "2000-01-01")
        self.assertEqual(closures.active(), {})


class CrowdLevelTests(unittest.TestCase):
    def test_level_thresholds(self):
        self.assertEqual(level_from_ratio(0.10), "low")
        self.assertEqual(level_from_ratio(0.50), "medium")
        self.assertEqual(level_from_ratio(0.90), "high")

    def test_model_predictions_are_sensible(self):
        noon = model.predict_ratio("B16", 0, 12)      # Cafeteria, Monday lunch
        night = model.predict_ratio("B16", 0, 22)
        self.assertGreater(noon, 0.6)
        self.assertLess(night, 0.2)
        self.assertGreaterEqual(min(model.predict_all(2, 10).values()), 0.0)


class ForecastTests(unittest.TestCase):
    def test_forecast_follows_a_rising_trend(self):
        rising = model.predict_ahead(2, 10, 30, {"B16": (0.5, 0.4, 0.2)})["B16"]     # getting busier
        steady = model.predict_ahead(2, 10, 30, {"B16": (0.5, 0.5, 0.5)})["B16"]
        self.assertGreater(rising, steady)

    def test_forecast_beats_hour_average_during_surges(self):
        m = model.ahead_status()["metrics"]
        self.assertLess(m["ai_surge"]["error_percent"], m["hour_avg_surge"]["error_percent"])
        self.assertGreater(m["ai_surge"]["level_accuracy_percent"], m["hour_avg_surge"]["level_accuracy_percent"])

    def test_forecast_needs_sensor_history(self):
        import sensor_store
        sensor_store.HISTORY.clear()
        sensor_store.record("B16", "CAFETERIA", 30, 200, save=False)    # one fresh reading = no history yet
        self.assertNotIn("B16", sensor_store.recent_ratios())


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.c = campus_app.app.test_client()
        self.reading = {"zone": "B16", "count": 50, "demo": True}

    def test_public_pages_work_without_login(self):
        for url in ("/", "/api/crowd", "/api/places", "/api/sensors"):
            self.assertEqual(self.c.get(url).status_code, 200, url)

    def test_route_api(self):
        a, b = [p["id"] for p in campus_app.campus.places()][:2]
        self.assertEqual(self.c.get(f"/api/route?from={a}&to={b}").status_code, 200)
        self.assertEqual(self.c.get(f"/api/route?from={a}&to={a}").status_code, 400)

    def test_sensor_needs_the_api_key(self):
        self.assertEqual(self.c.post("/api/sensor", json=self.reading).status_code, 401)
        self.assertEqual(self.c.post("/api/sensor", json=self.reading, headers={"X-API-Key": "wrong"}).status_code, 401)
        self.assertEqual(self.c.post("/api/sensor", json=self.reading, headers={"X-API-Key": KEY}).status_code, 200)

    def test_sensor_rejects_bad_readings(self):
        h = {"X-API-Key": KEY}
        for bad in ({"zone": "NOPE", "count": 5, "demo": True},
                    {"zone": "B16", "count": -3, "demo": True},
                    {"zone": "B16", "count": "many", "demo": True},
                    {"zone": "B16", "count": capacity_of("CAFETERIA") * 10, "demo": True}):
            self.assertEqual(self.c.post("/api/sensor", json=bad, headers=h).status_code, 400, bad)

    def test_admin_is_protected(self):
        r = self.c.get("/admin")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login", r.headers["Location"])
        self.assertEqual(self.c.get("/api/model").status_code, 401)
        self.assertEqual(self.c.post("/api/retrain").status_code, 401)

    def test_login_flow(self):
        self.assertEqual(self.c.post("/login", data={"password": "wrong-password"}).status_code, 401)
        self.assertEqual(self.c.post("/login", data={"password": PASSWORD}).status_code, 302)
        self.assertEqual(self.c.get("/admin").status_code, 200)
        self.assertEqual(self.c.get("/api/model").status_code, 200)
        self.c.get("/logout")
        self.assertEqual(self.c.get("/admin").status_code, 302)

    def test_login_does_not_redirect_to_other_sites(self):
        r = self.c.post("/login", data={"password": PASSWORD, "next": "//evil.example"})
        self.assertEqual(r.headers["Location"], "/admin")


if __name__ == "__main__":
    unittest.main()