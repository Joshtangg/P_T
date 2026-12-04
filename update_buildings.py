"""Replace the building outlines in campus.geojson with more accurate ones.  Nothing else changes
(ids, names, entrances, paths stay the same, so routing, labels, 3D and crowd data keep working).

Usage:   python update_buildings.py traced.geojson
  traced.geojson = polygons you drew (geojson.io, QGIS, JOSM...). Each polygon needs a property  id  (e.g. "B16")
  that matches the building in campus.geojson. Polygons without a matching id are listed and ignored.
A backup is saved as campus.geojson.bak, and entrances that are now far from their building are reported."""
import json
import math
import shutil
import sys

KEEP = "campus.geojson"
M_LAT = 110540
M_LON = 111320 * math.cos(math.radians(7.31))


def ring_of(geom):
    return geom["coordinates"][0] if geom["type"] == "Polygon" else geom["coordinates"][0][0]


def dist_to_ring(pt, ring):
    px, py = pt[0] * M_LON, pt[1] * M_LAT
    best = 1e18
    for a, b in zip(ring, ring[1:] + ring[:1]):
        ax, ay, bx, by = a[0] * M_LON, a[1] * M_LAT, b[0] * M_LON, b[1] * M_LAT
        dx, dy = bx - ax, by - ay
        t = 0 if dx == dy == 0 else max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
        best = min(best, math.hypot(px - ax - t * dx, py - ay - t * dy))
    return best


def main(traced_path):
    with open(KEEP, encoding="utf-8") as f:
        campus = json.load(f)
    with open(traced_path, encoding="utf-8") as f:
        traced = json.load(f)
    shutil.copyfile(KEEP, KEEP + ".bak")

    new = {}
    for ft in traced["features"]:
        if ft["geometry"]["type"] in ("Polygon", "MultiPolygon") and ft.get("properties", {}).get("id"):
            new[ft["properties"]["id"]] = ft["geometry"]
    known = {ft["properties"]["id"] for ft in campus["features"] if ft["properties"].get("kind") == "building"}

    replaced = []
    for ft in campus["features"]:
        p = ft["properties"]
        if p.get("kind") == "building" and p["id"] in new:
            ft["geometry"] = new[p["id"]]
            replaced.append(p["id"])
    with open(KEEP, "w", encoding="utf-8") as f:
        json.dump(campus, f)

    print(f"Replaced {len(replaced)} building outlines. Backup: {KEEP}.bak")
    print("Traced ids that match no building (ignored):", sorted(set(new) - known) or "none")
    print("Buildings you did not trace (kept as before):", sorted(known - set(new)) or "none")

    rings = {ft["properties"]["id"]: ring_of(ft["geometry"]) for ft in campus["features"] if ft["properties"].get("kind") == "building"}
    far = []
    for ft in campus["features"]:
        p = ft["properties"]
        if p.get("kind") == "entrance" and p.get("building") in replaced:
            d = dist_to_ring(ft["geometry"]["coordinates"], rings[p["building"]])
            if d > 8:
                far.append((p["id"], p["building"], round(d)))
    if far:
        print("\nThese entrances are now more than 8 m from their building. Move them closer, or the route will start in the air:")
        for e, b, d in far:
            print(f"  {e} ({b}): {d} m away")
    else:
        print("All entrances are still within 8 m of their building.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])