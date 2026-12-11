"""Heights of the tracks: swissTLM3D where it has them, one solve.

swissTLM3D maps the railways as 3D lines (tlm_oev_eisenbahn), on bridges
and inside tunnels too: that is the height of a track, not the terrain (a
31 m grid in the base tier, which knows no embankment and no cutting).
Every station of every track takes the height of the nearest TLM line of
its own level (under ground / not); stations without one (outside
Switzerland, a track swisstopo has not got) take the terrain.

The solve then makes one smooth profile per track that fits by
construction: tracks share the height of the node they meet in, and tracks
lying side by side (a double track line, the tracks of a station, the two
routes of a turnout) are level with each other.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import spsolve
from scipy.spatial import cKDTree

from .net import DECK, GROUND, TUBE

TLM_GPKG = "/Volumes/Data1/scenery_in_world/swisstlm3d/SWISSTLM3D_2026_LV95_LN02.gpkg"
TLM_REACH_M = 12.0
BED_OVER_GROUND_M = 0.6     # sleeper top over the terrain where only the terrain is known
STIFF_M = 90.0
SIDE_TIE_M = 6.0            # tracks this close are level with each other
SAME_TIE_M = 2.4            # ... and these are one piece of ground (a turnout)
CROSS_M = 4.5               # tracks this close in plan on two levels pass over each other
CROSS_OVER_TUBE_M = 6.6     # sleeper top over sleeper top: a tube's flat ceiling under a track
CROSS_OVER_OPEN_M = 6.9     # ... a deck over a track with its wires


def load_tlm(bbox, gpkg=TLM_GPKG):
    """(points over ground [(e, n, z)], points under ground) of the TLM
    railway lines in the box, every 5 m."""
    if not Path(gpkg).exists():
        return np.zeros((0, 3)), np.zeros((0, 3))
    import pyogrio
    import shapely
    df = pyogrio.read_dataframe(gpkg, layer="tlm_oev_eisenbahn", bbox=tuple(bbox),
                                columns=["objektart", "verkehrsmittel", "kunstbaute", "stufe", "ausser_betrieb"])
    over, under = [], []
    for row in df.itertuples(index=False):
        if row.verkehrsmittel != "Bahn" or row.objektart != "Normalspur":
            continue
        g = row.geometry
        for part in getattr(g, "geoms", [g]):
            c = np.asarray(part.coords, dtype=float)
            if c.shape[1] < 3 or len(c) < 2:
                continue
            d = np.hypot(np.diff(c[:, 0]), np.diff(c[:, 1]))
            s = np.concatenate(([0.0], np.cumsum(d)))
            n = max(1, int(math.ceil(s[-1] / 5.0)))
            t = np.linspace(0.0, s[-1], n + 1)
            q = np.column_stack([np.interp(t, s, c[:, k]) for k in range(3)])
            try:
                level = int(row.stufe)
            except (TypeError, ValueError):
                level = 0
            (under if (row.kunstbaute == "Tunnel" or level < 0) else over).append(q)
    cat = lambda L: np.vstack(L) if L else np.zeros((0, 3))        # noqa: E731
    return cat(over), cat(under)


def _median(v, k=4):
    out = v.copy()
    n = len(v)
    for i in range(n):
        w = v[max(0, i - k):min(n, i + k + 1)]
        w = w[~np.isnan(w)]
        if len(w):
            out[i] = np.median(w)
    return out


def targets(net, terrain, tlm):
    """t.zt = target height of the sleeper top per station, t.zw = weight."""
    over, under = tlm
    trees = [cKDTree(a[:, :2]) if len(a) else None for a in (over, under)]
    n_tlm = n_all = 0
    for t in net.tracks.values():
        zt = np.full(len(t.p), np.nan)
        order = (1, 0) if t.mode == TUBE else (0, 1)
        for which in order:
            tree, arr = trees[which], (over, under)[which]
            if tree is None:
                continue
            need = np.isnan(zt)
            if not need.any():
                break
            d, i = tree.query(t.p[need], k=4, distance_upper_bound=TLM_REACH_M)
            ok = np.isfinite(d)
            zz = np.where(ok, arr[np.minimum(i, len(arr) - 1), 2], np.nan)
            w = np.where(ok, 1.0 / (d + 1.0) ** 2, 0.0)
            sw = w.sum(axis=1)
            val = np.full(len(d), np.nan)
            good = sw > 0
            val[good] = np.nansum(zz[good] * w[good], axis=1) / sw[good]
            idx = np.flatnonzero(need)
            zt[idx] = val
        # a spike is a line of another level picked up near a portal or a flyover
        if np.isfinite(zt).sum() >= 3:
            med = _median(zt)
            zt[np.abs(zt - med) > 1.5] = np.nan
        zw = np.where(np.isfinite(zt), 1.0, 0.0)
        n_tlm += int(np.isfinite(zt).sum())
        n_all += len(zt)
        zt = zt - 0.2                                  # TLM: about the rail top
        if t.mode == GROUND:
            miss = np.isnan(zt)
            for k in np.flatnonzero(miss):
                h = terrain.sample(float(t.p[k, 0]), float(t.p[k, 1])) if terrain is not None else float("nan")
                if h == h:
                    zt[k], zw[k] = h + BED_OVER_GROUND_M, 0.25
        t.zt, t.zw = zt, zw
    net.stats["stations"] = n_all
    net.stats["stations_tlm_pct"] = round(100.0 * n_tlm / max(1, n_all), 1)


def solve(net, terrain, tlm):
    targets(net, terrain, tlm)
    tracks = list(net.tracks.values())
    base, n = {}, 0
    for t in tracks:
        base[t.id] = n
        n += len(t.p)
    nvar = {}
    for ref in net.nodes:
        nvar[ref] = n
        n += 1
    R, C, V, B = [], [], [], []
    rows = 0

    def add(cols, coefs, rhs, w):
        nonlocal rows
        for c, k in zip(cols, coefs):
            R.append(rows)
            C.append(c)
            V.append(k * w)
        B.append(rhs * w)
        rows += 1

    owner = np.empty(sum(len(t.p) for t in tracks), dtype=np.int64)
    P = np.vstack([t.p for t in tracks])
    ZT = np.concatenate([t.zt for t in tracks])
    MODE = np.concatenate([np.full(len(t.p), t.mode) for t in tracks])
    for t in tracks:
        b0, m = base[t.id], len(t.p)
        owner[b0:b0 + m] = t.id
        for i in range(m):
            if t.zw[i] > 0:
                add([b0 + i], [1.0], float(t.zt[i]), float(t.zw[i]))
            else:
                add([b0 + i], [1.0], 0.0, 1e-5)          # keeps the system regular
        for i in range(1, m - 1):
            h0, h1 = t.s[i] - t.s[i - 1], t.s[i + 1] - t.s[i]
            if h0 < 1e-6 or h1 < 1e-6:
                continue
            hm = (h0 + h1) / 2
            add([b0 + i - 1, b0 + i, b0 + i + 1], [1 / (h0 * hm), -(1 / (h0 * hm) + 1 / (h1 * hm)), 1 / (h1 * hm)], 0.0,
                STIFF_M * STIFF_M * math.sqrt(hm / 5.0))
        add([b0, nvar[t.a]], [1.0, -1.0], 0.0, 100.0)
        add([b0 + m - 1, nvar[t.b]], [1.0, -1.0], 0.0, 100.0)
    # a line runs through a node without a kink in its gradient
    for ref, legs in net.nodes.items():
        if len(legs) != 2:
            continue
        (ta, ea), (tb, eb) = legs
        A, Bt = net.tracks[ta], net.tracks[tb]
        if len(A.p) < 2 or len(Bt.p) < 2:
            continue
        ia0 = base[ta] + (0 if ea == 0 else len(A.p) - 1)
        ia1 = base[ta] + (1 if ea == 0 else len(A.p) - 2)
        ib0 = base[tb] + (0 if eb == 0 else len(Bt.p) - 1)
        ib1 = base[tb] + (1 if eb == 0 else len(Bt.p) - 2)
        ha = abs(A.s[1] - A.s[0]) if ea == 0 else abs(A.s[-1] - A.s[-2])
        hb = abs(Bt.s[1] - Bt.s[0]) if eb == 0 else abs(Bt.s[-1] - Bt.s[-2])
        if ha > 1e-3 and hb > 1e-3:
            add([ia1, ia0, ib0, ib1], [1 / ha, -1 / ha, -1 / hb, 1 / hb], 0.0, STIFF_M * 4.0)
    # tracks side by side are level with each other
    tree = cKDTree(P)
    pairs = tree.query_pairs(SIDE_TIE_M, output_type="ndarray")
    ties = 0
    if len(pairs):
        a, b = pairs[:, 0], pairs[:, 1]
        za, zb = ZT[a], ZT[b]
        both = np.isfinite(za) & np.isfinite(zb)
        # the same kind of track, or a deck beside a track on the ground at its height (an abutment)
        keep = (owner[a] != owner[b]) & ((MODE[a] == MODE[b]) | (both & (np.abs(za - zb) < 0.6)))
        keep &= ~(both & (np.abs(za - zb) > 1.2))        # two levels (a flyover's ramp)
        a, b = a[keep], b[keep]
        d = np.hypot(P[a, 0] - P[b, 0], P[a, 1] - P[b, 1])
        for i, j, dd in zip(a, b, d):
            add([int(i), int(j)], [1.0, -1.0], 0.0, 25.0 if dd < SAME_TIE_M else 2.0)
        ties = len(a)
    # a track passing over another keeps the room the lower one needs (TLM has
    # the tight boxes of the real flyovers, less than the kit's sections):
    # solve, hold the pairs that came out too close apart, solve again
    cross = np.zeros((0, 2), dtype=np.int64)
    if len(pairs):
        a, b = pairs[:, 0], pairs[:, 1]
        d = np.hypot(P[a, 0] - P[b, 0], P[a, 1] - P[b, 1])
        cross = pairs[(owner[a] != owner[b]) & (d < CROSS_M)]
    held = set()
    for _round in range(6):
        A = coo_matrix((V, (R, C)), shape=(rows, n)).tocsr()
        z = spsolve((A.T @ A).tocsc(), A.T @ np.array(B))
        if len(cross) == 0:
            break
        a, b = cross[:, 0], cross[:, 1]
        dz = z[a] - z[b]
        need = np.where(np.where(dz > 0, MODE[b], MODE[a]) == TUBE, CROSS_OVER_TUBE_M, CROSS_OVER_OPEN_M)
        new = 0
        for i, j, h, nd in zip(a, b, dz, need):
            if 2.5 < abs(h) < nd - 0.03 and (int(i), int(j)) not in held:
                held.add((int(i), int(j)))
                add([int(i), int(j)], [1.0, -1.0], float(nd if h > 0 else -nd), 6.0)
                new += 1
        if new == 0:
            break
    net.stats["crossings_spread"] = len({(int(owner[i]), int(owner[j])) for i, j in held})
    worst = 0.0
    for t in tracks:
        t.z = z[base[t.id]:base[t.id] + len(t.p)].copy()
        ds = np.diff(t.s)
        ok = ds > 1.0
        if ok.any():
            worst = max(worst, float(np.abs(np.diff(t.z)[ok] / ds[ok]).max()))
    net.stats["side_ties"] = ties
    net.stats["max_grade_pct"] = round(worst * 1000.0) / 10.0
    dev = np.concatenate([np.abs(t.z - t.zt)[t.zw >= 1.0] for t in tracks]) if tracks else np.zeros(0)
    if len(dev):
        net.stats["tlm_dev_p50_p99_m"] = [round(float(np.percentile(dev, 50)), 2), round(float(np.percentile(dev, 99)), 2)]
    return net
