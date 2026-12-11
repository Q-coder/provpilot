"""Terrain corridors of several bakes on one terrain.

The road bake and the rail bake both make the ground follow what they
build. Each bake starts from the pristine tiles (terrain_base) of the tiles
it touches, so it would wipe the other's corridors there. Therefore every
bake saves the corridors it cut (`save`), and after cutting its own it
replays the other layers' corridors on the tiles it is about to write
(`replay`): a tile is always base + roads + rails, whoever wrote it last.
"""
from __future__ import annotations

import pickle
from pathlib import Path

import numpy as np

import build_world_roads as bwr


RAIL_CAP_CELLS = 1.45      # bwr.bake_corridor: no terrain pixel around a track's bed stays above it


def _dir(region_dir: Path) -> Path:
    return Path(region_dir) / "terrain_corridors"


def save(region_dir, layer, items, box=None, part=None):
    """items = [(pts (n, 2), profile (n,), half width)]. With `box` the
    layer's saved corridors outside the box are kept (a partial bake). With
    `part` the box is a file of its own, <layer>/<part>.pkl (a region baked
    box by box, side by side: roadnet.bake_all)."""
    d = _dir(region_dir)
    d.mkdir(parents=True, exist_ok=True)
    new = [(np.asarray(p, dtype=float), np.asarray(z, dtype=float), float(h)) for p, z, h in items]
    if part is not None:
        (d / layer).mkdir(exist_ok=True)
        tmp = d / layer / f"{part}.pkl.tmp"
        pickle.dump(new, open(tmp, "wb"))
        tmp.replace(tmp.with_suffix(""))
        return
    f = d / f"{layer}.pkl"
    old = []
    if box is not None and f.exists():
        e0, n0, e1, n1 = box
        for pts, prof, half in pickle.load(open(f, "rb")):
            c = pts.mean(axis=0)
            if not (e0 <= c[0] < e1 and n0 <= c[1] < n1):
                old.append((pts, prof, half))
    pickle.dump(old + new, open(f, "wb"))


_memo = {}


def layer_items(f):
    """A corridor file's items with their bounds (lo (n, 2), hi (n, 2)),
    read once per process (and inherited by forked workers)."""
    key = (str(f), f.stat().st_mtime_ns)
    if key not in _memo:
        items = pickle.load(open(f, "rb"))
        if items:
            lo = np.array([p.min(axis=0) - h - 60.0 for p, _z, h in items])
            hi = np.array([p.max(axis=0) + h + 60.0 for p, _z, h in items])
        else:
            lo = hi = np.zeros((0, 2))
        _memo[key] = (items, lo, hi)
    return _memo[key]


def layer_files(region_dir, but=None):
    """[(layer, file)] of every saved layer except `but`."""
    d = _dir(region_dir)
    out = [(f.stem, f) for f in sorted(d.glob("*.pkl"))]
    out += [(sub.name, f) for sub in sorted(d.iterdir()) if sub.is_dir() for f in sorted(sub.glob("*.pkl"))]
    return [(layer, f) for layer, f in out if layer != but]


def replay(terrain, region_dir, layer, protect=None):
    """Cut the corridors of every other layer into the tiles this bake
    writes (the dirty ones and those its own corridors touch). Call after
    the bake's own corridors, before terrain.resolve_corridors()."""
    allowed = set(terrain.dirty) | set(terrain.acc)
    if not allowed:
        return 0
    tm = terrain.tile_m
    ks = np.array(sorted(allowed))
    box_lo, box_hi = ks.min(axis=0), ks.max(axis=0) + tm
    n = 0
    for name, f in layer_files(region_dir, but=layer):
        items, lo, hi = layer_items(f)
        near = np.nonzero((hi[:, 0] >= box_lo[0]) & (lo[:, 0] <= box_hi[0]) & (hi[:, 1] >= box_lo[1]) & (lo[:, 1] <= box_hi[1]))[0] if len(items) else []
        for i in near:
            pts, prof, half = items[i]
            hit = any((te, tn) in allowed
                      for te in range(int(lo[i, 0] // tm) * tm, int(hi[i, 0] // tm) * tm + 1, tm)
                      for tn in range(int(lo[i, 1] // tm) * tm, int(hi[i, 1] // tm) * tm + 1, tm))
            if hit:
                n += bwr.bake_corridor(terrain, [(float(a), float(b)) for a, b in pts], prof, half, protect,
                                       cap_cells=RAIL_CAP_CELLS if name == "rails" else 0.75)
    for k in list(terrain.acc):
        if k not in allowed:
            del terrain.acc[k]          # a tile this bake does not own stays as it is
    return n
