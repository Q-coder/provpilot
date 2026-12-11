"""The railways of the region, for the road bake.

The rail bake (scripts/railnet) knows the height of every track from
swissTLM3D; the roads fit themselves to it. `load` reads the tracks the rail
bake wrote (<region>/rails/tracks.json), `crossings` finds where a road
crosses a track and what the road has to do there, `beds` gives the track
beds as polygons so that verges and banks end before them.

  road over the track   (a bridge, a higher layer; any road over a tube)
                        the roadway clears the wires, or the tube's shell
  road under the track  (a tunnel, a lower layer; any road under a rail bridge)
                        the track clears the road, or the road tube's shell
  the same level        a level crossing: the roadway lies in the rail top
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import shapely

GROUND, DECK, TUBE = 0, 1, 2
RAIL_TOP_M = 0.172
BED_HALF_M = 2.65              # ballast crown and shoulder
OVER_WIRES_M = 7.6             # roadway over the sleeper top: wires 5.5, messenger 6.9, the deck
OVER_TUBE_M = 7.8              # ... over a rail tube: crown 6.5, shell, some cover
UNDER_TRACK_M = 6.6            # sleeper top over the roadway below: 5 m of room, the rail deck
UNDER_TRACK_TUBE_M = 9.0       # ... over the roadway of a road tube: its vault, shell and the bed


def load(region_dir):
    """[{p (n, 2), z (n,), mode, layer}] or [] when no railway is baked."""
    f = Path(region_dir) / "rails" / "tracks.json"
    if not f.exists():
        return []
    out = []
    for t in json.load(open(f)).get("tracks", {}).values():
        a = np.asarray(t["pts"], dtype=float)
        if len(a) >= 2:
            out.append({"p": a[:, :2], "z": a[:, 2], "mode": int(t.get("mode", GROUND)), "layer": int(t.get("layer", 0))})
    return out


def rail_level(t):
    return t["layer"] * 10 + (5 if t["mode"] == DECK else 0) - (5 if t["mode"] == TUBE else 0)


def crossings(net, rails, level):
    """[(edge, station, kind, height)]: kind "over" (the road is at least
    `height`), "under" (at most), "level" (it is `height`). level(e, i) is
    the road's level number (roadnet.heights.level)."""
    if not rails:
        return []
    lines = np.array([shapely.LineString(t["p"]) for t in rails], dtype=object)
    tree = shapely.STRtree(lines)
    out = []
    for e in net.edges.values():
        if e.dead or len(e.p) < 2:
            continue
        road = shapely.LineString(e.p)
        for k in tree.query(road, predicate="intersects"):
            t = rails[k]
            x = shapely.intersection(road, lines[k])
            for pt in shapely.get_coordinates(x):
                i = int(np.argmin(np.hypot(e.p[:, 0] - pt[0], e.p[:, 1] - pt[1])))
                j = int(np.argmin(np.hypot(t["p"][:, 0] - pt[0], t["p"][:, 1] - pt[1])))
                zr = float(t["z"][j])
                lr, lt = level(e, i), rail_level(t)
                tube = bool(e.tube[i])
                if lr > lt:
                    out.append((e, i, "over", zr + (OVER_TUBE_M if t["mode"] == TUBE else OVER_WIRES_M)))
                elif lr < lt:
                    out.append((e, i, "under", zr - (UNDER_TRACK_TUBE_M if tube else UNDER_TRACK_M)))
                elif t["mode"] == GROUND and not e.bridge[i] and not e.tunnel[i]:
                    out.append((e, i, "level", zr + RAIL_TOP_M))
    return out


def beds(rails, chunk=12):
    """[(polygon, sleeper top)] of the track beds in the open."""
    out = []
    for t in rails:
        if t["mode"] == TUBE:
            continue
        n = len(t["p"])
        for i0 in range(0, n - 1, chunk):
            i1 = min(n - 1, i0 + chunk)
            g = shapely.LineString(t["p"][i0:i1 + 1]).buffer(BED_HALF_M, cap_style="flat")
            out.append((g, float(t["z"][i0:i1 + 1].mean())))
    return out
