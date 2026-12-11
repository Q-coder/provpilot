#!/usr/bin/env python3
"""roadnet bake of a whole region: box by box, several at a time.

  cd scripts
  ../.venv/bin/python3 -m roadnet.bake_all --region switzerland-base \\
      --region-dir /Volumes/Data1/provpilot/build/roadnet-test/Switzerland \\
      --pbf /Volumes/Data1/scenery_in_world/osm/switzerland-latest.osm.pbf --jobs 10

The region's terrain tiles give the area. It is cut into boxes of --tiles x
--tiles terrain tiles; each box is baked by roadnet.bake.bake_box from the
ways of one OSM read of the whole region, in a worker process. A box owns
its tiles (road tiles, terrain) and writes parts/<E0>_<N0>.json; at the end
the parts become manifest.json, terrain_holes.json and roadmap.json. A box
whose part exists is skipped (--redo bakes it again), so a stopped run
goes on where it was. The rail bake comes first (the roads fit themselves
to rails/tracks.json) and once more afterwards: docs/RAIL_KIT.md.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import traceback
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import build_world_roads as bwr          # noqa: E402

from . import bake, osm, rails as railways   # noqa: E402

TILE = bwr.TILE_M
G = {}      # the parent's data, inherited by the forked workers


def _box_ways(box, margin):
    e0, n0, e1, n1 = box
    lo, hi = G["lo"], G["hi"]
    sel = np.nonzero((hi[:, 0] >= e0 - margin) & (lo[:, 0] <= e1 + margin) & (hi[:, 1] >= n0 - margin) & (lo[:, 1] <= n1 + margin))[0]
    out = []
    for i in sel:
        w = G["ways"][i]
        p = G["pts"][i]
        if ((p[:, 0] >= e0 - margin) & (p[:, 0] <= e1 + margin) & (p[:, 1] >= n0 - margin) & (p[:, 1] <= n1 + margin)).any():
            out.append(w)
    return out


def _box_rails(box, margin):
    e0, n0, e1, n1 = box
    lo, hi = G["rlo"], G["rhi"]
    if not len(lo):
        return []
    sel = np.nonzero((hi[:, 0] >= e0 - margin) & (lo[:, 0] <= e1 + margin) & (hi[:, 1] >= n0 - margin) & (lo[:, 1] <= n1 + margin))[0]
    return [G["rails"][i] for i in sel]


def _work(box):
    a = G["args"]
    t0 = time.time()
    try:
        ways = _box_ways(box, a.margin)
        if not ways:
            # nothing here: the tiles of an earlier bake go, the part says so
            out = G["out_dir"]
            for te in range(int(box[0]), int(box[2]), TILE):
                for tn in range(int(box[1]), int(box[3]), TILE):
                    (out / f"roads_{te}_{tn}.glb").unlink(missing_ok=True)
                    (out / f"roads_{te}_{tn}.ways.json").unlink(missing_ok=True)
            (out / "parts").mkdir(exist_ok=True)
            json.dump({"schema_version": 1, "stats": {"box": list(box), "ways": 0, "tiles": 0, "seconds": 0.0}, "tiles": {}, "holes": [], "roads": []},
                      open(out / "parts" / f"{int(box[0])}_{int(box[1])}.json", "w"))
            return box, 0, 0, time.time() - t0, ""
        st = bake.bake_box(a.region, G["region_dir"], G["out_dir"], box, ways, _box_rails(box, a.margin), corridor=not a.no_corridor, part=True,
                           log=lambda *_: None)
        return box, len(ways), st["tiles"], time.time() - t0, ""
    except Exception:           # one bad box must not stop the region
        return box, -1, 0, time.time() - t0, traceback.format_exc()


def merge(region, out_dir, simplify_m=4.0, map_classes=99):
    """parts/*.json -> manifest.json, terrain_holes.json, roadmap.json;
    road tiles no part names are deleted."""
    from . import emit
    out_dir = Path(out_dir)
    tiles, holes, lines = {}, [], []
    for f in sorted((out_dir / "parts").glob("*.json")):
        d = json.load(open(f))
        tiles.update(d["tiles"])
        holes += d["holes"]
        for l in d["roads"]:
            if l["rank"] > map_classes:
                continue
            p = np.asarray(l["pts"], dtype=float)
            keep = emit._dp(p, simplify_m) if len(p) > 2 else range(len(p))
            lines.append({"rank": l["rank"], "tunnel": l["tunnel"], "pts": [[round(float(p[k, 0])), round(float(p[k, 1]))] for k in keep]})
    stale = 0
    names = {t["file"] for t in tiles.values()}
    for f in out_dir.glob("roads_*.glb"):
        if f.name not in names:
            f.unlink()
            f.with_suffix("").with_suffix(".ways.json").unlink(missing_ok=True)
            stale += 1
    bake.write_manifest(region, out_dir, tiles)
    json.dump({"schema_version": 1, "holes": holes}, open(out_dir / "terrain_holes.json", "w"))
    json.dump({"schema_version": 1, "roads": lines}, open(out_dir / "roadmap.json", "w"), separators=(",", ":"))
    return len(tiles), len(holes), len(lines), stale


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--region", required=True)
    ap.add_argument("--pbf", default="")
    ap.add_argument("--region-dir", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--bbox", nargs=4, type=float, metavar=("E0", "N0", "E1", "N1"), help="only the boxes touching this (default: the whole terrain)")
    ap.add_argument("--tiles", type=int, default=12, help="box edge in terrain tiles")
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--classes", default="minor", choices=("major", "minor", "all"))
    ap.add_argument("--margin", type=float, default=bake.osm_margin())
    ap.add_argument("--no-corridor", action="store_true", help="leave the terrain as it is")
    ap.add_argument("--redo", action="store_true", help="bake boxes again whose part exists")
    ap.add_argument("--merge-only", action="store_true")
    args = ap.parse_args()
    region_dir, out_dir = bake.region_dirs(args.region, args.region_dir, args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    if not args.merge_only:
        tm = TILE
        have = np.array([[int(v) for v in f.stem.split("_")[1:3]] for f in (region_dir / "terrain").glob("tile_*.raw")])
        full = (int(have[:, 0].min()), int(have[:, 1].min()), int(have[:, 0].max()) + tm, int(have[:, 1].max()) + tm)
        pbf = Path(args.pbf) if args.pbf else bwr.OSM_CACHE / (bwr.GEOFABRIK.get(args.region, args.region).split("/")[-1] + "-latest.osm.pbf")
        ways = osm.load(pbf, full, region_dir.parent / "osm_cache", margin=0.0, classes=bake.road_classes(args.classes))
        pts = [np.asarray(w["pts"], dtype=float) for w in ways]
        G.update(ways=ways, pts=pts, lo=np.array([p.min(axis=0) for p in pts]), hi=np.array([p.max(axis=0) for p in pts]))
        print(f"OSM: {len(ways)} road ways of the region ({time.time() - t0:.0f} s)", flush=True)
        rails = railways.load(region_dir)
        G.update(rails=rails, rlo=np.array([t["p"].min(axis=0) for t in rails]).reshape(-1, 2), rhi=np.array([t["p"].max(axis=0) for t in rails]).reshape(-1, 2))
        print(f"railways: {len(rails)} tracks of the rail bake to fit the roads to", flush=True)
        if not args.no_corridor:
            from railnet import corridors as layers
            for _layer, f in layers.layer_files(region_dir, but="roads"):
                layers.layer_items(f)           # read once here, the workers inherit it
        G.update(args=args, region_dir=region_dir, out_dir=out_dir)
        step = args.tiles * tm
        tiles_have = {(int(a), int(b)) for a, b in have}
        boxes = []
        for be in range(full[0], full[2], step):
            for bn in range(full[1], full[3], step):
                box = (float(be), float(bn), float(min(be + step, full[2])), float(min(bn + step, full[3])))
                if args.bbox and not (box[2] > args.bbox[0] and box[0] < args.bbox[2] and box[3] > args.bbox[1] and box[1] < args.bbox[3]):
                    continue
                if not any((te, tn) in tiles_have for te in range(be, be + step, tm) for tn in range(bn, bn + step, tm)):
                    continue
                if not args.redo and (out_dir / "parts" / f"{be}_{bn}.json").exists():
                    continue
                boxes.append(box)
        # the densest first: the long boxes do not end up alone at the end
        lo, hi = G["lo"], G["hi"]
        weight = lambda b: int(((hi[:, 0] >= b[0]) & (lo[:, 0] <= b[2]) & (hi[:, 1] >= b[1]) & (lo[:, 1] <= b[3])).sum())      # noqa: E731
        boxes.sort(key=weight, reverse=True)
        print(f"{len(boxes)} boxes of {args.tiles} x {args.tiles} tiles to bake, {args.jobs} at a time", flush=True)
        done = fails = 0
        # One forked process per box, ended with os._exit: a worker that
        # exits the normal way tears down PROJ's database handle inherited
        # from the parent, which crashes on macOS ("Python quit
        # unexpectedly", once per box). The result comes back in a file.
        res_dir = out_dir / "parts" / "_run"
        res_dir.mkdir(parents=True, exist_ok=True)
        todo, running = list(boxes), {}

        def reap():
            nonlocal done, fails
            pid, status = os.wait()
            box = running.pop(pid)
            f = res_dir / f"{pid}.json"
            try:
                _box, n_ways, n_tiles, secs, err = json.load(open(f))
                f.unlink()
            except (OSError, ValueError):
                n_ways, n_tiles, secs, err = -1, 0, 0.0, f"the worker ended without a result (status {status})"
            done += 1
            if err:
                fails += 1
                print(f"FAILED box {int(box[0])} {int(box[1])}:\n{err}", flush=True)
            print(f"  box {done} / {len(boxes)}: {int(box[0])} {int(box[1])}, {n_ways} ways, {n_tiles} tiles, {secs:.0f} s (at {time.time() - t0:.0f} s)", flush=True)

        while todo or running:
            while todo and len(running) < args.jobs:
                box = todo.pop(0)
                sys.stdout.flush()
                pid = os.fork()
                if pid == 0:
                    code = 1
                    try:
                        json.dump(_work(box), open(res_dir / f"{os.getpid()}.json", "w"))
                        code = 0
                    finally:
                        os._exit(code)
                running[pid] = box
            reap()
        try:
            res_dir.rmdir()
        except OSError:
            pass
        print(f"{done - fails} boxes baked, {fails} failed", flush=True)
    nt, nh, nl, stale = merge(args.region, out_dir)
    print(f"{nt} road tiles, {nh} terrain cut-outs, {nl} map lines; {stale} stale tiles removed ({time.time() - t0:.0f} s)")


if __name__ == "__main__":
    main()
