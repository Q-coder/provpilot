#!/usr/bin/env python3
"""railnet bake: OSM tracks + swissTLM3D heights -> Scenery3D rail tiles.

Writes <region>/rails/rails_<E>_<N>.glb and manifest.json in the road tiles'
format (drawn by S3DRoadManager with roads.gdshader: the scenery library
adds a region's rails/ beside its roads/), terrain_holes.json for the
tunnels that lie in the surface, and with --corridor the terrain under the
tracks.

  cd scripts
  ../.venv/bin/python3 -m railnet.bake --region switzerland-base \\
      --region-dir /Volumes/Data1/provpilot/build/roadnet-test/Switzerland \\
      --bbox 2674000 1244000 2702000 1288000 --corridor \\
      --route "Schaffhausen,Bülach,Zürich Oerlikon,Zürich Hauptbahnhof" \\
      --route "Schaffhausen,Winterthur,Effretikon,Zürich Flughafen,Zürich Oerlikon"

--bbox is the box the OSM data is read for. Without --route every track in
it is built; with routes the tracks within --reach of the cheapest path
through the named stations. See docs/RAIL_KIT.md.
"""
from __future__ import annotations

import argparse
import json
import math
import pickle
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import build_world_roads as bwr          # noqa: E402

from . import corridors, emit, graph, heights, net as rnet, osm   # noqa: E402

TILE = bwr.TILE_M


def cut_corridors(net, terrain, protect):
    items = []
    half = emit.rk.BED_HALF + emit.rk.SHOULDER_OUT
    for t in net.tracks.values():
        if t.mode != rnet.GROUND or len(t.p) < 2:
            continue
        items.append((t.p.copy(), t.z - emit.GROUND_UNDER_M, half))
    px = 0
    for pts, prof, h in items:
        px += bwr.bake_corridor(terrain, [(float(a), float(b)) for a, b in pts], prof, h, protect, cap_cells=corridors.RAIL_CAP_CELLS)
    return items, px


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--region", required=True)
    ap.add_argument("--bbox", nargs=4, type=float, required=True, metavar=("E0", "N0", "E1", "N1"))
    ap.add_argument("--pbf", action="append", default=[], help="OSM extract (repeat for a line that crosses a border)")
    ap.add_argument("--region-dir", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--route", action="append", default=[], help="comma list of station names")
    ap.add_argument("--home", action="store_true", help="with --route: also every track of the first --pbf (a country's whole network plus lines abroad)")
    ap.add_argument("--reach", type=float, default=250.0, help="tracks this far from a route are built too (m)")
    ap.add_argument("--corridor", action="store_true", help="re-write the terrain so the ground follows the tracks")
    ap.add_argument("--only", nargs=4, type=float, metavar=("E0", "N0", "E1", "N1"), help="emit only this box (a test; no terrain, no manifest clean-up)")
    ap.add_argument("--preview", default="", help="PNG of the baked meshes of --only")
    ap.add_argument("--tlm", default=heights.TLM_GPKG)
    ap.add_argument("--goal", default="Zürich Hauptbahnhof", help="the station the switches are set towards (tracks.json)")
    args = ap.parse_args()
    regs = json.load(open(bwr.ROOT / "scripts" / "world_regions.json"))
    regs = regs["regions"] if isinstance(regs, dict) else regs
    reg = next((r for r in regs if r["id"] == args.region), None)
    if reg is None:
        sys.exit("unknown region " + args.region)
    region_dir = Path(args.region_dir) if args.region_dir else bwr.BUILD_ROOT / args.region / reg["subdir"]
    out_dir = Path(args.out) if args.out else region_dir / "rails"
    pbfs = [Path(p) for p in args.pbf] or [bwr.OSM_CACHE / (bwr.GEOFABRIK.get(args.region, args.region).split("/")[-1] + "-latest.osm.pbf")]
    t0 = time.time()
    data = osm.load(pbfs, tuple(args.bbox), region_dir.parent / "osm_cache")
    print(f"OSM: {len(data['tracks'])} track ways, {len(data['platforms'])} platforms ({time.time() - t0:.0f} s)")
    net = rnet.build(data)
    if args.route:
        rnet.select(net, data, [[s.strip() for s in r.split(",")] for r in args.route], args.reach,
                    keep_ways=[w["id"] for w in data["tracks"] if w.get("src", 0) == 0] if args.home else ())
    rnet.smooth(net)
    terrain = bwr.Terrain(region_dir / "terrain")
    heights.solve(net, terrain, heights.load_tlm(tuple(args.bbox), args.tlm))
    km = {m: round(sum(t.length for t in net.tracks.values() if t.mode == m) / 1000.0, 1) for m in (0, 1, 2)}
    print(f"tracks: {len(net.tracks)}, km on the ground / on decks / in tubes: {km[0]} / {km[1]} / {km[2]}")
    if args.corridor and not args.only:
        items, px = cut_corridors(net, terrain, bwr.airport_protection(region_dir))
        corridors.save(region_dir, "rails", items)
        for k in terrain.acc:
            terrain.dirty.add(k)
        other = corridors.replay(terrain, region_dir, "rails", bwr.airport_protection(region_dir))
        terrain.resolve_corridors()
        print(f"corridors: {px} terrain pixels (+ {other} of the other layers)")
    T = emit.emit(net, data, terrain, box=tuple(args.only) if args.only else None,
                  progress=lambda a, b: print(f"  cell {a} / {b} ({time.time() - t0:.0f} s)", flush=True))
    print("network:", json.dumps(dict(net.stats)))
    if not args.only:
        nt, ns = graph.build(net, data, emit.Extras(net, data, emit.find_mouths(net)), args.goal, out_dir)
        print(f"track graph: {nt} tracks, {ns} stations, switches set towards {args.goal}")
    if args.preview and args.only:
        from roadnet import preview
        preview.render_tiles(T, tuple(args.only), args.preview, px_per_m=min(10.0, 6000.0 / max(args.only[2] - args.only[0], args.only[3] - args.only[1])))
    out_dir.mkdir(parents=True, exist_ok=True)
    tiles_meta = {}
    manifest_path = out_dir / "manifest.json"
    if args.only and manifest_path.exists():
        tiles_meta = json.load(open(manifest_path)).get("tiles", {})
    keep = set()
    for (te, tn), buf in T.bufs.items():
        if not buf.v:
            continue
        key = f"{te}_{tn}"
        path = out_dir / f"rails_{key}.glb"
        bwr.write_glb(path, buf)
        (out_dir / f"rails_{key}.ways.json").write_text("[]")
        tiles_meta[key] = {"file": path.name, "center_e": te + TILE / 2, "center_n": tn + TILE / 2, "segments": len(buf.idx) // 3}
        keep.add(path.name)
    if not args.only:
        for f in out_dir.glob("rails_*.glb"):
            if f.name not in keep:
                f.unlink()
                f.with_suffix("").with_suffix(".ways.json").unlink(missing_ok=True)
    json.dump({"schema_version": 1, "region": args.region, "built": time.strftime("%Y-%m-%d"),
               "source": "OpenStreetMap, swissTLM3D (railnet)", "conversion_origin_e": bwr.CONV_E, "conversion_origin_n": bwr.CONV_N,
               "elevation_baked": True, "shader": "roads", "tile_size_m": TILE, "tiles": tiles_meta, "tile_count": len(tiles_meta),
               "ways_sidecar": True, "designs": []}, open(manifest_path, "w"))
    json.dump({"schema_version": 1, "holes": T.holes}, open(out_dir / "terrain_holes.json", "w"))
    print(f"terrain cut-outs: {len(T.holes)}")
    if args.corridor and not args.only:
        print(f"terrain: {terrain.flush()} tiles written")
    print(f"{len(keep)} rail tiles in {out_dir}, {T.tris} triangles ({time.time() - t0:.0f} s)")
    return net


if __name__ == "__main__":
    main()
