#!/usr/bin/env python3
"""roadnet bake: OSM -> network of matching parts -> Scenery3D road tiles.

Writes the same tiles build_world_roads.py writes (roads_<E>_<N>.glb,
manifest.json; drawn by S3DRoadManager with roads.gdshader), so the runtime
needs no change. One box per run; a whole region is baked box by box, in
parallel, by roadnet.bake_all.

  .venv/bin/python3 -m roadnet.bake --region switzerland-base \\
      --bbox 2681000 1252000 2689000 1260000 --corridor        (run from scripts/)

See docs/ROAD_PARTS.md.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import build_world_roads as bwr          # terrain tiles, corridor writer, glb writer   # noqa: E402

from . import emit, graph, heights, layout, mapping, osm, rails as railways   # noqa: E402

TILE = bwr.TILE_M


def corridors(net, terrain, protect):
    px = 0
    for e in net.edges.values():
        if e.dead:
            continue
        on_ground = ~(e.bridge.astype(bool) | e.tunnel.astype(bool))
        half = float(max(-e.eL.min(), e.eR.max())) + max(max(mapping.section(int(k))["out_w"]) for k in set(e.sec.tolist()))
        for i, k in layout._runs(on_ground):
            pts = [(float(q[0]), float(q[1])) for q in e.p[i:k + 1]]
            px += bwr.bake_corridor(terrain, pts, e.z[i:k + 1], half, protect)
    for objs in (net.junctions.values(), net.roundabouts.values()):
        for o in objs:
            if "z" not in o or o.get("tube"):       # a junction inside a tunnel leaves the ground alone
                continue
            c = o["c"]
            r = o.get("r_out", 0.0) + 8.0 if "r_out" in o else float(np.hypot(*(o["poly"] - c).T).max())
            px += bwr.bake_corridor(terrain, [(float(c[0]) - 1.0, float(c[1])), (float(c[0]) + 1.0, float(c[1]))], np.array([o["z"], o["z"]]), r, protect)
    return px


def build_network(ways):
    net = graph.build(ways)
    layout.build(net)
    for j in net.junctions.values():
        j["poly"] = layout.junction_polygon(net, j)
        j["tube"] = layout.junction_in_tube(net, j)
    for rb in net.roundabouts.values():
        rb["pave"] = layout.roundabout_polygons(net, rb)
    return net


def bake_box(region, region_dir, out_dir, bbox, ways, rails, corridor=True, part=False, log=print):
    """Bake the roads of one LV95 box (aligned to the tiles) from `ways`
    (the OSM ways touching the box and a margin around it).

    The box owns its tiles: only they are written, road tiles and terrain.
    What lies in the margin is built too, so that roads, junctions and the
    ground arrive at the box's edge as the neighbour box builds them, but it
    is the neighbour's to write.

    part=False merges the box into manifest.json, terrain_holes.json and
    roadmap.json; part=True writes parts/<E0>_<N0>.json instead (bake_all
    merges the parts, so boxes can run side by side)."""
    from railnet import corridors as layers
    t0 = time.time()
    region_dir, out_dir = Path(region_dir), Path(out_dir)
    e0, n0, e1, n1 = bbox
    terrain = bwr.Terrain(region_dir / "terrain")
    own = set()
    if corridor:
        terrain.reset_box(e0, n0, e1, n1)
        own = set(terrain.dirty)
    net = build_network(ways)
    heights.solve(net, terrain, rails)
    if corridor:
        # every corridor is recorded, and the other layers' corridors (the
        # railways: scripts/railnet) are cut again into the tiles this bake
        # resets: a tile is base + roads + rails whoever wrote it last
        rec, cut = [], bwr.bake_corridor
        protect = bwr.airport_protection(region_dir)

        def recording(terrain_, pts, prof, half, protect=None):
            rec.append((np.asarray(pts, dtype=float), np.asarray(prof, dtype=float), float(half)))
            return cut(terrain_, pts, prof, half, protect)

        bwr.bake_corridor = recording
        try:
            px = corridors(net, terrain, protect)
        finally:
            bwr.bake_corridor = cut
        layers.save(region_dir, "roads", rec, box=(e0, n0, e1, n1), part=f"{int(e0)}_{int(n0)}" if part else None)
        other = layers.replay(terrain, region_dir, "roads", protect)
        for k in list(terrain.acc):
            if k not in own:
                del terrain.acc[k]          # a neighbour box's tile: it cuts these roads itself
        terrain.resolve_corridors()
        terrain.dirty &= own
        log(f"corridors: {px} terrain pixels (+ {other} of the other layers)")
    T = emit.emit(net, terrain, rails=rails)
    log("network: " + json.dumps(dict(net.stats)))
    out_dir.mkdir(parents=True, exist_ok=True)
    tiles_meta = {}
    te0, tn0 = int(math.floor(e0 / TILE)) * TILE, int(math.floor(n0 / TILE)) * TILE
    gone = []
    for te in range(te0, int(math.ceil(e1 / TILE)) * TILE, TILE):
        for tn in range(tn0, int(math.ceil(n1 / TILE)) * TILE, TILE):
            key = f"{te}_{tn}"
            path = out_dir / f"roads_{key}.glb"
            buf = T.bufs.get((te, tn))
            if buf is None or not buf.v:
                if path.exists():
                    path.unlink()
                path.with_suffix("").with_suffix(".ways.json").unlink(missing_ok=True)
                gone.append(key)
                continue
            bwr.write_glb(path, buf)
            (out_dir / f"roads_{key}.ways.json").write_text("[]")
            tiles_meta[key] = {"file": path.name, "center_e": te + TILE / 2, "center_n": tn + TILE / 2, "segments": len(buf.idx) // 3}
    inside = lambda x, y, m=0.0: e0 - m <= x < e1 + m and n0 - m <= y < n1 + m      # noqa: E731
    # terrain cut-outs over the tubes that show (S3DTileManager reads them from the road directory)
    holes = [h for h in T.holes if inside((h[0] + h[2]) / 2, (h[1] + h[3]) / 2)] if part else list(T.holes)
    # the road map of the simulator (VfrMap): every edge as a line with its class
    lines = []
    for e in net.edges.values():
        if e.dead or len(e.p) < 2:
            continue
        mid = e.p[len(e.p) // 2]
        if not inside(mid[0], mid[1]):
            continue
        keep = emit._dp(e.p, 2.0)
        lines.append({"rank": int(e.rank.min()), "tunnel": bool(e.tunnel.all()), "pts": [[round(float(e.p[k, 0]), 1), round(float(e.p[k, 1]), 1)] for k in keep]})
    if corridor:
        log(f"terrain: {terrain.flush()} tiles written")
    stats = {"box": [e0, n0, e1, n1], "ways": len(ways), "tiles": len(tiles_meta), "seconds": round(time.time() - t0, 1), "network": dict(net.stats)}
    if part:
        (out_dir / "parts").mkdir(exist_ok=True)
        tmp = out_dir / "parts" / f"{int(e0)}_{int(n0)}.json.tmp"
        json.dump({"schema_version": 1, "stats": stats, "tiles": tiles_meta, "holes": holes, "roads": lines}, open(tmp, "w"))
        tmp.replace(tmp.with_suffix(""))
    else:
        merge_box(region, out_dir, (e0, n0, e1, n1), tiles_meta, gone, holes, lines, log)
    log(f"{len(tiles_meta)} road tiles in {out_dir} ({time.time() - t0:.0f} s)")
    return stats


def write_manifest(region, out_dir, tiles_meta):
    json.dump({"schema_version": 1, "region": region, "built": time.strftime("%Y-%m-%d"), "source": "OpenStreetMap (roadnet)",
               "conversion_origin_e": bwr.CONV_E, "conversion_origin_n": bwr.CONV_N, "elevation_baked": True, "shader": "roads",
               "tile_size_m": TILE, "tiles": tiles_meta, "tile_count": len(tiles_meta), "ways_sidecar": True, "designs": []},
              open(Path(out_dir) / "manifest.json", "w"))


def merge_box(region, out_dir, box, tiles_meta, gone, holes, lines, log=print):
    """One box into the region's files; what other boxes wrote stays."""
    e0, n0, e1, n1 = box
    out_dir = Path(out_dir)
    manifest_path = out_dir / "manifest.json"
    tiles = {}
    if manifest_path.exists():
        try:
            old = json.load(open(manifest_path))
            if old.get("conversion_origin_e") == bwr.CONV_E:
                tiles = old.get("tiles", {})
        except (OSError, ValueError):
            pass
    for k in gone:
        tiles.pop(k, None)
    tiles.update(tiles_meta)
    write_manifest(region, out_dir, tiles)
    holes_path = out_dir / "terrain_holes.json"
    kept = []
    if holes_path.exists():
        try:
            kept = [h for h in json.load(open(holes_path)).get("holes", [])
                    if not (e0 - 400 <= (h[0] + h[2]) / 2 < e1 + 400 and n0 - 400 <= (h[1] + h[3]) / 2 < n1 + 400)]   # the OSM margin
        except (OSError, ValueError):
            kept = []
    json.dump({"schema_version": 1, "holes": kept + holes}, open(holes_path, "w"))
    log(f"terrain cut-outs: {len(holes)} here, {len(kept) + len(holes)} in all")
    roadmap_path = out_dir / "roadmap.json"
    old_lines = []
    if roadmap_path.exists():
        try:
            old_lines = [l for l in json.load(open(roadmap_path)).get("roads", [])
                         if not (e0 <= l["pts"][len(l["pts"]) // 2][0] < e1 and n0 <= l["pts"][len(l["pts"]) // 2][1] < n1)]
        except (OSError, ValueError, KeyError, IndexError):
            old_lines = []
    json.dump({"schema_version": 1, "roads": old_lines + lines}, open(roadmap_path, "w"))


def region_dirs(region, region_dir="", out=""):
    regs = json.load(open(bwr.ROOT / "scripts" / "world_regions.json"))
    regs = regs["regions"] if isinstance(regs, dict) else regs
    reg = next((r for r in regs if r["id"] == region), None)
    if reg is None:
        sys.exit("unknown region " + region)
    region_dir = Path(region_dir) if region_dir else bwr.BUILD_ROOT / region / reg["subdir"]
    return region_dir, (Path(out) if out else region_dir / "roads")


def road_classes(which):
    return osm.ROAD_CLASSES + (osm.MINOR_CLASSES if which != "major" else ()) + (osm.SERVICE_CLASSES if which == "all" else ())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--region", required=True)
    ap.add_argument("--bbox", nargs=4, type=float, required=True, metavar=("E0", "N0", "E1", "N1"))
    ap.add_argument("--pbf", default="")
    ap.add_argument("--region-dir", default="", help="region directory (default: the build root's)")
    ap.add_argument("--out", default="")
    ap.add_argument("--cache", default="", help="directory for the OSM extract cache")
    ap.add_argument("--corridor", action="store_true", help="re-write the terrain tiles so the ground follows the roads")
    ap.add_argument("--classes", default="minor", choices=("major", "minor", "all"),
                    help="major: motorway .. tertiary; minor (default): + unclassified, residential, living_street; all: + service")
    ap.add_argument("--margin", type=float, default=osm_margin(), help="OSM ways this far around the box are built too (m)")
    args = ap.parse_args()
    region_dir, out_dir = region_dirs(args.region, args.region_dir, args.out)
    pbf = Path(args.pbf) if args.pbf else bwr.OSM_CACHE / (bwr.GEOFABRIK.get(args.region, args.region).split("/")[-1] + "-latest.osm.pbf")
    t0 = time.time()
    ways = osm.load(pbf, tuple(args.bbox), Path(args.cache) if args.cache else region_dir.parent / "osm_cache",
                    margin=args.margin, classes=road_classes(args.classes))
    print(f"OSM: {len(ways)} road ways ({time.time() - t0:.0f} s)")
    rails = railways.load(region_dir)
    print(f"railways: {len(rails)} tracks of the rail bake to fit the roads to")
    bake_box(args.region, region_dir, out_dir, tuple(args.bbox), ways, rails, corridor=args.corridor)


def osm_margin():
    """The margin a box is baked with. The height solve smooths along the
    roads, so what a box builds near its edge depends on the roads beyond
    it: with 1.5 km the two sides of a seam agree (measured at Kloten:
    90 % of the stations to the millimetre, the worst 13 cm; with 300 m the
    worst was 24 cm)."""
    return 1500.0


if __name__ == "__main__":
    main()
