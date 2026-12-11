"""Meshes of the railways, drawn with the rail kit.

Tracks run into each other (turnouts, crossings, the throat of a station),
lie side by side on one bed and pass platforms, so a railway is not drawn
track by track: the world is cut into cells of 128 m, and in every cell all
tracks of one level are ONE kit `Plan` in world coordinates (beds, platforms,
sleeper bands, rails in painter's order), draped over a height field made
from the tracks' profiles. The overlay joins what overlaps: a turnout is the
union of two tracks, like the kit's turnout element. Cells meet in their
straight edges (the plan's ports), where both sides have the same points.

  ground   bed, platforms, sleeper bands, rails; ballast shoulders and a
           bank into the terrain along the outer boundary
  deck     the same on a deck with walkways and parapets, fascia and soffit
  tube     slab floor, rails, walls along the envelope of the tracks (and
           platforms: an underground station is a hall), a vault from wall
           to wall; where the tube lies in the terrain surface its shell
           with a lid and a cut-out in the terrain (as for the roads)

Not cell bound: portal walls, piers / arches / truss under a bridge, the
catenary (masts, gantries, wires) along the chains of tracks, signals,
buffer stops, platform roofs and station buildings.
"""
from __future__ import annotations

import math
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import shapely
from scipy.spatial import cKDTree

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rail_kit"))
import build_world_roads as bwr            # noqa: E402
from roadnet import emit as remit          # noqa: E402
import railkit as rk                       # noqa: E402

from . import net as rnet                  # noqa: E402
from .net import DECK, GROUND, TUBE        # noqa: E402

kit = rk.kit
TILE = bwr.TILE_M
CELL = 128.0
NEAR_M = 16.0              # tracks this far outside a cell still shape its height field
LEVEL_M = 2.5              # tracks further apart in height are another level
BANK = (4.0, 2.6, "Bank")  # beyond the ballast foot, into the terrain
GROUND_UNDER_M = 0.35      # terrain corridor under the sleeper top
HOOD_COVER_M, HOOD_REACH_M, HOOD_PORTAL_M = 2.0, 35.0, 12.0
PIER_EVERY_M = 28.0
CLEAR_M = 2.3              # nothing stands nearer to a track's axis
SLAB_M = 0.75              # sleeper top of a track over the ceiling of a tube it crosses (bed and slab)
LOW_CEIL_M = 4.8           # a tube's ceiling is never lower
K_PAVE, K_CONCRETE, K_LINE = remit.K_PAVE, remit.K_CONCRETE, remit.K_LINE
K_BALLAST, K_RAIL, K_WALL, K_ROOF = 8, 9, 15, 14
# Vertex colours are linear. Kind 8 is the ballast shader (sleepers where
# |UV.x| < 1.3), kind 9 the rail (steel head where |UV.x| < 0.036).
remit.MATS.update({
    "Ballast": ((77, 71, 64), K_BALLAST), "SleeperBand": ((77, 71, 64), K_BALLAST),
    "Rail": ((120, 118, 110), K_RAIL), "RailSide": ((120, 118, 110), K_RAIL),
    "Platform": ((50, 50, 53), K_PAVE), "PlatformEdge": ((132, 132, 127), K_PAVE),
    "Stone": ((112, 106, 96), K_LINE), "Steel": ((56, 74, 71), K_LINE), "Roof": ((118, 122, 126), K_LINE),
    "Wire": ((30, 26, 22), K_LINE), "Insulator": ((90, 48, 24), K_LINE), "SignalBody": ((26, 26, 28), K_LINE),
    "LightRed": ((230, 13, 13), K_LINE), "LightGreen": ((13, 190, 50), K_LINE), "LightAmber": ((240, 150, 13), K_LINE),
    "LightWhite": ((250, 250, 240), K_LINE), "BufferRed": ((168, 13, 10), K_LINE),
    "Wall": ((184, 173, 148), K_WALL), "RoofFlat": ((105, 105, 108), K_LINE),
    "TunnelFloor": ((70, 70, 67), remit.K_TUN_ROAD), "TunBand": ((92, 90, 85), remit.K_TUN_ROAD),
    "TunRail": ((120, 118, 110), remit.K_TUN_ROAD), "TunPlatform": ((60, 60, 63), remit.K_TUN_ROAD),
    "TunPlatformEdge": ((132, 132, 127), remit.K_TUN_ROAD), "TunWire": ((40, 36, 32), remit.K_TUN_WALL),
})
TUBE_REMAP = {"SleeperBand": "TunBand", "Ballast": "TunBand", "Rail": "TunRail", "RailSide": "TunRail", "Platform": "TunPlatform",
              "PlatformEdge": "TunPlatformEdge", "MarkWhite": "TunMark", "Wire": "TunWire"}
HOOD_REMAP = {"Earth": "TunEarth", "Concrete": "TunShell", "Bank": "TunEarth"}


class RailSink(remit.TileSink):
    """TileSink that gives the track materials the UVs their shaders read."""

    def __init__(self, T, origin=None, remap=None, band=None):
        super().__init__(T, way=0, remap=remap)
        self.origin, self.band = origin, band

    def face(self, pts, mat, uvs=None):
        mat = rk.side_mat(pts, mat)
        if self.origin is None:
            self.origin = (math.floor(pts[0][0] / 64.0) * 64.0, math.floor(pts[0][1] / 64.0) * 64.0)
        ox, oy = self.origin
        if mat == "SleeperBand" and self.band is not None:
            uvs = self.band(pts)
        elif mat in ("Ballast", "SleeperBand"):
            uvs = [(100.0 + p[0] - ox, p[1] - oy) for p in pts]          # gravel only: far from the sleepers' x
        elif mat == "Rail":
            uvs = [(0.0, p[0] - ox + p[1] - oy) for p in pts]
        elif mat == "RailSide":
            uvs = [(1.0, p[0] - ox + p[1] - oy) for p in pts]
        elif uvs is None:
            uvs = [(p[0] - ox, p[1] - oy) for p in pts]
        super().face(pts, mat, uvs)


class Null(kit.Sink):
    def face(self, pts, mat, uvs=None):
        pass


# ── segments of all tracks ──────────────────────────────────────────────────
def thin(t, tol=0.02, max_m=40.0):
    """Indices of the stations a track needs: the others lie within `tol`
    of the chord between their kept neighbours (plan and height)."""
    n = len(t.p)
    keep = [0]
    a = 0
    while a < n - 1:
        b = a + 1
        while b < n - 1:
            c = b + 1
            if t.s[c] - t.s[a] > max_m:
                break
            f = ((t.s[a + 1:c] - t.s[a]) / (t.s[c] - t.s[a]))[:, None]
            dev = np.abs(t.p[a] + (t.p[c] - t.p[a]) * f - t.p[a + 1:c]).max()
            dz = np.abs(t.z[a] + (t.z[c] - t.z[a]) * f[:, 0] - t.z[a + 1:c]).max()
            if dev > tol or dz > tol:
                break
            b = c
        keep.append(b)
        a = b
    force = getattr(t, "force", None)
    if force is not None and force.any():
        keep = sorted(set(keep) | set(np.flatnonzero(force).tolist()))
    return np.array(keep)


def mark_under(net, st):
    """t.force: the stations of a tube where a track passes over it at little
    height. They are all kept, so that the ceiling can follow that track."""
    top = rk.TUN_WALL_H + rk.TUN_RISE + rk.TUN_SHELL + SLAB_M + 1.0
    n = 0
    for t in net.tracks.values():
        if t.mode != TUBE:
            continue
        f = np.zeros(len(t.p), dtype=bool)
        for k, near in enumerate(st.tree.query_ball_point(t.p, 8.0)):
            if near:
                near = np.array(near)
                dz = st.Z[near][st.mode[near] != TUBE] - t.z[k]
                f[k] = bool(((dz > 2.5) & (dz < top)).any())
        if f.any():
            f[1:] |= f[:-1].copy()
            f[:-1] |= f[1:].copy()
            t.force = f
            n += 1
    return n


def fix_end_normals(net):
    """Tracks that meet in a node end across the same line there: two that
    run on into each other, and the legs of a switch (else their strips
    leave wedges open between them, a hand wide at a parapet)."""
    for ref, legs in net.nodes.items():
        if len(legs) < 2:
            continue
        ds = []
        for tid, end in legs:
            t = net.tracks[tid]
            nl = t.nl[0 if end == 0 else -1]
            tg = np.array([nl[1], -nl[0]])                 # along the track's own direction
            ds.append(tg if end == 0 else -tg)             # into the leg
        sg = [1.0 if float(np.dot(d, ds[0])) >= 0.0 else -1.0 for d in ds]
        axis = sum(d * k for d, k in zip(ds, sg))
        axis = axis / max(1e-9, float(np.hypot(*axis)))
        if len(set(sg)) < 2 or min(float(np.dot(d * k, axis)) for d, k in zip(ds, sg)) < (0.9 if len(legs) == 2 else 0.975):
            continue                                       # a dead end, a kink, a crossing of two lines
        for (tid, end), k in zip(legs, sg):
            tg = axis * k * (1.0 if end == 0 else -1.0)
            net.tracks[tid].nl[0 if end == 0 else -1] = np.array([-tg[1], tg[0]])


class Segs:
    """All track segments (between kept stations) as arrays."""

    def __init__(self, net):
        A, B, zA, zB, nA, nB, sA, sB, tid, mode = [], [], [], [], [], [], [], [], [], []
        self.first = {}
        k = 0
        for t in net.tracks.values():
            ix = thin(t)
            t.kept = ix
            m = len(ix) - 1
            if m < 1:
                continue
            self.first[t.id] = (k, m)
            A.append(t.p[ix[:-1]]); B.append(t.p[ix[1:]])
            zA.append(t.z[ix[:-1]]); zB.append(t.z[ix[1:]])
            nA.append(t.nl[ix[:-1]]); nB.append(t.nl[ix[1:]])
            sA.append(t.s[ix[:-1]]); sB.append(t.s[ix[1:]])
            tid.append(np.full(m, t.id)); mode.append(np.full(m, t.mode))
            k += m
        cat = np.concatenate
        self.A, self.B, self.zA, self.zB = cat(A), cat(B), cat(zA), cat(zB)
        self.nA, self.nB, self.sA, self.sB = cat(nA), cat(nB), cat(sA), cat(sB)
        self.tid, self.mode = cat(tid), cat(mode)
        self.n = len(self.tid)
        lo = np.minimum(self.A, self.B)
        hi = np.maximum(self.A, self.B)
        self.cells_own, self.cells_near = defaultdict(list), defaultdict(list)
        for pad, dst in ((rk.DECK_HALF + 0.9, self.cells_own), (NEAR_M, self.cells_near)):
            c0 = np.floor((lo - pad) / CELL).astype(int)
            c1 = np.floor((hi + pad) / CELL).astype(int)
            for i in range(self.n):
                for cx in range(c0[i, 0], c1[i, 0] + 1):
                    for cy in range(c0[i, 1], c1[i, 1] + 1):
                        dst[(cx, cy)].append(i)

    def quads(self, idx, u0, u1):
        """(K, 4, 2) quads of the segments idx between the offsets u0 < u1 (left of the axis)."""
        A, B, nA, nB = self.A[idx], self.B[idx], self.nA[idx], self.nB[idx]
        return np.stack([A + nA * u0, B + nB * u0, B + nB * u1, A + nA * u1], axis=1)


class Surface:
    """Height field of a group of tracks: a track's own profile under it,
    blended between tracks."""

    def __init__(self, S, idx):
        self.A, self.B = S.A[idx], S.B[idx]
        self.zA, self.zB, self.sA = S.zA[idx], S.zB[idx], S.sA[idx]
        self.D = self.B - self.A
        self.L2 = np.maximum(1e-9, (self.D ** 2).sum(axis=1))
        self.L = np.sqrt(self.L2)
        self.cache = {}

    def _proj(self, Q):
        t = np.clip(((Q[:, None, :] - self.A[None]) * self.D[None]).sum(axis=2) / self.L2[None], 0.0, 1.0)
        C = self.A[None] + self.D[None] * t[:, :, None]
        d = np.hypot(Q[:, None, 0] - C[:, :, 0], Q[:, None, 1] - C[:, :, 1])
        return t, d

    def query(self, Q):
        Q = np.asarray(Q, dtype=float).reshape(-1, 2)
        out = np.empty(len(Q))
        for i in range(0, len(Q), 2000):
            t, d = self._proj(Q[i:i + 2000])
            z = self.zA[None] + (self.zB - self.zA)[None] * t
            w = 1.0 / np.maximum(d - 1.3, 0.02) ** 4
            out[i:i + 2000] = (w * z).sum(axis=1) / w.sum(axis=1)
        return out

    def prepare(self, v):
        if len(v):
            for p, z in zip(v, self.query(np.array(v))):
                self.cache[(p[0], p[1])] = float(z)

    def h(self, x, y):
        z = self.cache.get((x, y))
        if z is None:
            z = self.cache[(x, y)] = float(self.query(np.array([[x, y]]))[0])
        return z

    def band_uv(self, pts):
        c = np.array([[sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)]])
        _t, d = self._proj(c)
        k = int(np.argmin(d[0]))
        a, dv, l = self.A[k], self.D[k], self.L[k]
        out = []
        for p in pts:
            rx, ry = p[0] - a[0], p[1] - a[1]
            out.append(((dv[0] * ry - dv[1] * rx) / l, float(self.sA[k]) + (rx * dv[0] + ry * dv[1]) / l))
        return out


def _rings(geom, min_area=0.02):
    """Exterior rings of the polygons in a geometry."""
    out = []
    if geom is None or geom.is_empty:
        return out
    for g in shapely.get_parts(geom):
        if g.geom_type == "Polygon" and g.area > min_area:
            out.append(np.asarray(g.exterior.coords)[:-1])
        elif g.geom_type in ("MultiPolygon", "GeometryCollection"):
            out += _rings(g, min_area)
    return out


def _clip_quads(quads, box, bounds):
    """Quads as rings, those reaching out of the cell cut at its edge."""
    if len(quads) == 0:
        return []
    x0, y0, x1, y1 = bounds
    lo, hi = quads.min(axis=1), quads.max(axis=1)
    inside = (lo[:, 0] >= x0) & (lo[:, 1] >= y0) & (hi[:, 0] <= x1) & (hi[:, 1] <= y1)
    outside = (hi[:, 0] <= x0) | (hi[:, 1] <= y0) | (lo[:, 0] >= x1) | (lo[:, 1] >= y1)
    out = [q for q in quads[inside]]
    part = ~inside & ~outside
    if part.any():
        polys = shapely.polygons(quads[part])
        bad = ~shapely.is_valid(polys)
        if bad.any():
            polys[bad] = shapely.buffer(polys[bad], 0.0)
        for g in shapely.intersection(polys, box):
            out += _rings(g, 1e-4)
    return out


def _clusters(S, near, mode_of):
    """Groups of segment indices that are one surface: near each other in
    plan and height."""
    by = defaultdict(list)
    for i in near:
        by[mode_of(int(S.mode[i]))].append(i)
    out = []
    for md, idx in by.items():
        idx = np.array(idx)
        tids = np.unique(S.tid[idx])
        parent = {int(t): int(t) for t in tids}

        def find(a):
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        mid = (S.A[idx] + S.B[idx]) / 2.0
        zm = (S.zA[idx] + S.zB[idx]) / 2.0
        # long (thinned) segments: test their ends too
        P = np.vstack([mid, S.A[idx], S.B[idx]])
        Z = np.concatenate([zm, S.zA[idx], S.zB[idx]])
        own = np.concatenate([S.tid[idx]] * 3)
        tree = cKDTree(P)
        for a, b in tree.query_pairs(9.0, output_type="ndarray"):
            if own[a] != own[b] and abs(Z[a] - Z[b]) < LEVEL_M:
                ra, rb = find(int(own[a])), find(int(own[b]))
                if ra != rb:
                    parent[ra] = rb
        groups = defaultdict(list)
        for i in idx:
            groups[find(int(S.tid[i]))].append(int(i))
        out += [(md, np.array(g)) for g in groups.values()]
    return out


def _halls(S, groups, plats):
    """Tube groups on both sides of an underground platform are one hall
    (an island platform is wider than the reach that makes a group)."""
    tubes = [k for k, (md, _i) in enumerate(groups) if md == TUBE]
    if len(tubes) < 2 or not plats:
        return groups
    lines = {k: shapely.union_all(shapely.linestrings(np.stack([S.A[groups[k][1]], S.B[groups[k][1]]], axis=1))) for k in tubes}
    parent = {k: k for k in tubes}

    def find(a):
        while parent[a] != a:
            a = parent[a]
        return a

    for r in plats:
        poly = shapely.Polygon(r)
        at = [k for k in tubes if shapely.distance(lines[k], poly) < rk.PLAT_EDGE + 0.8]
        for k in at[1:]:
            parent[find(k)] = find(at[0])
    merged = defaultdict(list)
    for k in tubes:
        merged[find(k)].append(groups[k][1])
    return [g for k, g in enumerate(groups) if k not in parent] + [(TUBE, np.concatenate(v)) for v in merged.values()]


# ── platforms, crossings ────────────────────────────────────────────────────
class Layer:
    """Polygons with a spatial index: `clip(box)` gives the rings in a cell."""

    def __init__(self, geom):
        parts = [g for g in shapely.get_parts(geom) if g.geom_type == "Polygon" and g.area > 0.02] if geom is not None and not geom.is_empty else []
        self.parts = np.array(parts, dtype=object)
        self.tree = shapely.STRtree(self.parts) if len(parts) else None

    def clip(self, box):
        if self.tree is None:
            return []
        out = []
        for k in self.tree.query(box, predicate="intersects"):
            out += _rings(shapely.intersection(self.parts[k], box))
        return out


class Extras:
    """Platforms (per level class: 0 = in the open, 1 = under ground),
    their edge stones and safety lines, and the level crossings' pads."""

    def __init__(self, net, data, mouths=None):
        lines = {0: [], 1: []}
        for t in net.tracks.values():
            lines[1 if t.mode == TUBE else 0].append(shapely.LineString(t.p))
        self.lines = {k: np.array(v, dtype=object) for k, v in lines.items()}
        self.trees = {k: (shapely.STRtree(v) if len(v) else None) for k, v in self.lines.items()}
        plat = {0: [], 1: []}
        for p in data["platforms"]:
            pts = np.array(p["pts"])
            if p["area"] and len(pts) >= 4:
                g = shapely.Polygon(pts)
                if not g.is_valid:
                    g = g.buffer(0)
            elif len(pts) >= 2:
                g = shapely.LineString(pts).buffer(1.8, cap_style="flat")
            else:
                continue
            under = 1 if (p["tunnel"] or p["layer"] < 0 or p["level"] < 0) else 0
            for cls in (under, 1 - under):
                tr = self.trees[cls]
                if tr is not None and len(tr.query(g, predicate="dwithin", distance=6.0)):
                    plat[cls].append(g)
                    break
        self.plat, self.edge, self.line = {}, {}, {}
        for cls in (0, 1):
            if not plat[cls] or self.trees[cls] is None:
                self.plat[cls] = self.edge[cls] = self.line[cls] = None
                continue
            P = shapely.union_all(np.array(plat[cls], dtype=object))
            near = self.lines[cls][self.trees[cls].query(P, predicate="dwithin", distance=12.0)]
            Tl = shapely.union_all(near)
            # a platform that reaches past a tunnel mouth: the track of the other kind there cuts it too
            other = self.trees[1 - cls]
            if other is not None and mouths:
                at = shapely.union_all(shapely.buffer(shapely.points(np.array([m["p"] for m in mouths])), 80.0))
                more = self.lines[1 - cls][other.query(P, predicate="dwithin", distance=12.0)]
                if len(more):
                    Tl = shapely.union(Tl, shapely.intersection(shapely.union_all(more), at))
            e = rk.PLAT_EDGE
            P = shapely.union(P, shapely.intersection(P.buffer(2.2), Tl.buffer(e + 1.6)))
            P = shapely.difference(P, Tl.buffer(e, quad_segs=4))
            P = P.buffer(-0.15).buffer(0.15, join_style="mitre").simplify(0.03)
            self.plat[cls] = P
            self.edge[cls] = shapely.intersection(P, Tl.buffer(e + rk.PLAT_STONE, quad_segs=4))
            self.line[cls] = shapely.intersection(P, shapely.difference(Tl.buffer(e + rk.PLAT_LINE_IN + rk.PLAT_LINE_W, quad_segs=4),
                                                                         Tl.buffer(e + rk.PLAT_LINE_IN, quad_segs=4)))
        pads = []
        tree_all = self.trees[0]
        for ref, nd in net.node_info.items():
            if nd["kind"] not in ("level_crossing", "crossing") or tree_all is None:
                continue
            pt = shapely.Point(nd["pos"])
            k = tree_all.nearest(pt)
            ln = self.lines[0][k]
            if ln.distance(pt) > 3.0:
                continue
            s = ln.project(pt)
            a, b = ln.interpolate(max(0.0, s - 1.0)), ln.interpolate(min(ln.length, s + 1.0))
            d = np.array([b.x - a.x, b.y - a.y])
            d = d / max(1e-9, float(np.hypot(*d)))
            nrm = np.array([-d[1], d[0]])
            c = np.array(nd["pos"])
            ha = 3.5 if nd["kind"] == "level_crossing" else 1.5
            hw = rk.BED_HALF + 1.2
            pads.append(shapely.Polygon([c - d * ha - nrm * hw, c + d * ha - nrm * hw, c + d * ha + nrm * hw, c - d * ha + nrm * hw]))
        self.pads = shapely.union_all(np.array(pads, dtype=object)) if pads else None
        self.L = {("plat", c): Layer(self.plat[c]) for c in (0, 1)}
        self.L.update({("edge", c): Layer(self.edge[c]) for c in (0, 1)})
        self.L.update({("line", c): Layer(self.line[c]) for c in (0, 1)})
        self.L[("pads", 0)] = Layer(self.pads)


# ── one cell ────────────────────────────────────────────────────────────────
def _cell_ports(pl, b):
    x0, y0, x1, y1 = b
    m = 40.0
    pl.port((x0 - m, y0), (x1 + m, y0))
    pl.port((x0 - m, y1), (x1 + m, y1))
    pl.port((x0, y0 - m), (x0, y1 + m))
    pl.port((x1, y0 - m), (x1, y1 + m))


def _add(pl, rings, mat, z=0.0):
    for r in rings:
        pl.poly(r, mat, z)


def _in_group(rings, surf, others, reach=14.0):
    """The rings that belong to this group: nearer to it than to any other
    group of the cell."""
    out = []
    for r in rings:
        c = r.mean(axis=0)[None]
        d = float(surf._proj(c)[1].min())
        if d > reach:
            continue
        if any(float(o._proj(c)[1].min()) < d for o in others):
            continue
        out.append(r)
    return out


def _room(st, surf, b):
    """room(P) for the slopes beside a bed: they end before a lower track
    (a ramp beside the line it leaves). None where all tracks are level."""
    near = np.array(st.tree.query_ball_point(((b[0] + b[2]) / 2, (b[1] + b[3]) / 2), CELL * 0.75 + 10.0), dtype=int)
    zz = st.Z[near] if len(near) else np.zeros(0)
    if len(zz) == 0 or float(zz.max() - zz.min()) < 1.0:
        return None
    cache = {}
    full = rk.SHOULDER_OUT + BANK[0]

    def room(K):
        k = (K[0], K[1])
        r = cache.get(k)
        if r is None:
            d = st.low_dist(k, surf.h(K[0], K[1]), CLEAR_M + full)
            r = cache[k] = max(0.0, min(1.0, (d - CLEAR_M) / full))
        return r
    return room


def emit_cell(T, S, ext, terrain, key, hood_seg, mouths, st):
    cx, cy = key
    b = (cx * CELL, cy * CELL, (cx + 1) * CELL, (cy + 1) * CELL)
    box = shapely.box(*b)
    own = set(S.cells_own.get(key, ()))
    groups = _clusters(S, S.cells_near[key], lambda m: m)
    parts = {k: L.clip(box) for k, L in ext.L.items()} if groups else {}
    groups = _halls(S, groups, parts.get(("plat", 1), []))
    surfs = [(md, idx, Surface(S, idx)) for md, idx in groups]
    for md, idx, surf in surfs:
        mine = np.array([i for i in idx if i in own], dtype=int)
        cls = 1 if md == TUBE else 0
        others = [s for m2, _i, s in surfs if s is not surf and (m2 == TUBE) == (md == TUBE)]
        plats = _in_group(parts[("plat", cls)], surf, others)
        if len(mine) == 0 and not plats:
            continue
        edges = _in_group(parts[("edge", cls)], surf, others)
        lines = _in_group(parts[("line", cls)], surf, others)
        q = lambda u0, u1, sel=mine: _clip_quads(S.quads(sel, u0, u1), box, b) if len(sel) else []      # noqa: E731
        xf = lambda x, y, z, s=surf: (x, y, s.h(x, y) + z)                                                 # noqa: E731
        if md == GROUND:
            pl = kit.Plan(xf=xf, skirt=0.0)
            pl.prepare = surf.prepare
            beds = q(-rk.BED_HALF, rk.BED_HALF)
            _add(pl, beds, "Ballast")
            if len(idx) > 1:
                # one bed under tracks lying side by side: close the gaps between their crowns
                U = shapely.union_all(shapely.make_valid(shapely.polygons(S.quads(idx, -rk.BED_HALF, rk.BED_HALF))))   # a quad of a very tight curve can fold
                fill = shapely.difference(U.buffer(1.5, join_style="mitre").buffer(-1.5, join_style="mitre"), U)
                _add(pl, _rings(shapely.intersection(fill, box), 0.05), "Ballast")
            _add(pl, plats, "Platform", rk.PLAT_Z)
            _add(pl, edges, "PlatformEdge", rk.PLAT_Z)
            _add(pl, lines, "MarkWhite", rk.PLAT_Z)
            _add(pl, q(-rk.SLEEPER_L / 2, rk.SLEEPER_L / 2), "SleeperBand")
            _add(pl, _in_group(parts[("pads", 0)], surf, others, 6.0), "Asphalt", rk.RAIL_H)
            for sg in (1.0, -1.0):
                _add(pl, q(sg * rk.RAIL_U - rk.RAIL_HEAD / 2, sg * rk.RAIL_U + rk.RAIL_HEAD / 2), "Rail", rk.RAIL_H)
            _cell_ports(pl, b)
            sink = RailSink(T, (b[0], b[1]), band=surf.band_uv)
            pl.build(sink)
            rec = []
            room = _room(st, surf, b)
            if room is not None:
                surf.prepare([(P[0], P[1]) for P, _Q, _z in pl.boundary] + [(Q[0], Q[1]) for _P, Q, _z in pl.boundary])
            rk.shoulders(Null(), pl, lambda x, y, z: rec.append((x, y)) or (x, y, 0.0), bank=BANK, wall_mat="Concrete", room=room)
            surf.prepare(rec)
            rk.shoulders(sink, pl, xf, bank=BANK, wall_mat="Concrete", room=room)
            sink.flush()
        elif md == DECK:
            stone = bool(S.stone[mine].all()) if len(mine) else False
            mat = "Stone" if stone else "Concrete"
            pl = kit.Plan(xf=xf, skirt=rk.ARCH_DECK if stone else rk.DECK_DEPTH, skirt_mat=mat, soffit=mat)
            pl.prepare = lambda v, s=surf: s.prepare(v)
            _add(pl, q(-rk.DECK_HALF, rk.DECK_HALF), mat, rk.DECK_PARAPET_Z)
            _add(pl, q(-(rk.DECK_BED + rk.DECK_KERB), rk.DECK_BED + rk.DECK_KERB), mat, rk.DECK_KERB_Z)
            # bridges of tracks side by side seldom end in one line: a track that is
            # on the ground beside this deck, at its level, keeps its bed free of the walkway and the parapet
            for m2, idx2, _s2 in surfs:
                if m2 != GROUND:
                    continue
                mid2 = (S.A[idx2] + S.B[idx2]) / 2.0
                level = np.abs(surf.query(mid2) - (S.zA[idx2] + S.zB[idx2]) / 2.0) < 1.0
                beside = surf._proj(mid2)[1].min(axis=1) < rk.DECK_HALF + rk.BED_HALF + 3.0
                sel2 = idx2[level & beside]
                if len(sel2):
                    _add(pl, _clip_quads(S.quads(sel2, -rk.BED_HALF - 0.4, rk.BED_HALF + 0.4), box, b), None)
            _add(pl, q(-rk.DECK_BED, rk.DECK_BED), "Ballast")
            _add(pl, plats, "Platform", rk.PLAT_Z)
            _add(pl, edges, "PlatformEdge", rk.PLAT_Z)
            _add(pl, q(-rk.SLEEPER_L / 2, rk.SLEEPER_L / 2), "SleeperBand")
            for sg in (1.0, -1.0):
                _add(pl, q(sg * rk.RAIL_U - rk.RAIL_HEAD / 2, sg * rk.RAIL_U + rk.RAIL_HEAD / 2), "Rail", rk.RAIL_H)
            _cell_ports(pl, b)
            sink = RailSink(T, (b[0], b[1]), band=surf.band_uv)
            pl.build(sink)
            sink.flush()
        else:
            _emit_tube(T, S, b, box, idx, mine, surf, plats, edges, lines, q, xf, terrain, hood_seg, mouths, st)


def _closed(quads, extra=None, gap=0.3):
    """(union of the quads closed over gaps up to 2 * gap, what the closing
    added). Where three tracks meet in a switch their strips leave hairline
    wedges; two tubes a hand apart are one."""
    polys = shapely.polygons(quads)
    bad = ~shapely.is_valid(polys)
    if bad.any():
        polys[bad] = shapely.buffer(polys[bad], 0.0)
    raw = shapely.union_all(polys)
    if extra is not None:
        raw = shapely.union(raw, extra)
    env = raw.buffer(gap, join_style="mitre").buffer(-gap, join_style="mitre")
    return env, shapely.difference(env, raw)


def _emit_tube(T, S, b, box, idx, mine, surf, plats, edges, lines, q, xf, terrain, hood_seg, mouths, st):
    a = rk.TUN_HALF
    # the envelope the walls follow: the tracks' clearance and the platforms
    env, gaps = _closed(S.quads(idx, -a, a), shapely.union_all([shapely.Polygon(r) for r in plats]).buffer(0.01) if plats else None)
    fill = _rings(shapely.intersection(gaps, box), 1e-4)
    shapely.prepare(env)
    side = env.boundary
    near_mouths = [m for m in mouths if b[0] - 30 <= m["p"][0] <= b[2] + 30 and b[1] - 30 <= m["p"][1] <= b[3] + 30]
    mouth_lines, zones = [], []
    for m in near_mouths:
        p, n, f = np.array(m["p"]), np.array(m["n"]), np.array(m["fwd"])
        mouth_lines.append((tuple(p - n * (a + 0.4)), tuple(p + n * (a + 0.4))))
        # open from the mouth to the portal wall (mouths side by side rarely end in one plane)
        w, back, front = a + rk.TUN_SHELL + 0.4, p - f * 0.12, p + f * (min(m.get("lead", 0.0), 3.0) + 0.25)
        zones.append(shapely.Polygon([back - n * w, back + n * w, front + n * w, front - n * w]))
    zone = shapely.union_all(zones) if zones else None
    if zone is not None:
        side = shapely.difference(side, zone)
        shapely.prepare(zone)
    wall = {}

    def dw_prepare(v):
        if len(v):
            for p, d in zip(v, shapely.distance(shapely.points(np.array(v)), side)):
                wall[(p[0], p[1])] = float(d)

    def dw(x, y):
        d = wall.get((x, y))
        if d is None:
            d = wall[(x, y)] = float(shapely.distance(shapely.Point(x, y), side))
        return d

    # a track passing over the tube at little height: a flat ceiling under it
    capd = {}

    def cap_prepare(v):
        if len(v):
            arr = np.array(v)
            zb = np.array([surf.h(p[0], p[1]) for p in v])
            for p, c in zip(v, st.over(arr, zb, 4.5) - zb - SLAB_M):
                capd[(p[0], p[1])] = max(LOW_CEIL_M, float(c))

    def cap(x, y):
        c = capd.get((x, y))
        if c is None:
            cap_prepare([(x, y)])
            c = capd[(x, y)]
        return c

    def prep(v):
        surf.prepare(v)
        dw_prepare(v)
        cap_prepare(v)

    def ports(pl):
        _cell_ports(pl, b)
        for l in mouth_lines:
            pl.port(*l)

    if len(mine) == 0 and not plats:
        return
    # floor
    pl = kit.Plan(xf=xf, skirt=0.0)
    pl.prepare = surf.prepare
    _add(pl, q(-a, a), "TunnelFloor")
    _add(pl, fill, "TunnelFloor")
    _add(pl, plats, "Platform", rk.PLAT_Z)
    _add(pl, edges, "PlatformEdge", rk.PLAT_Z)
    _add(pl, lines, "MarkWhite", rk.PLAT_Z)
    _add(pl, q(-rk.SLEEPER_L / 2, rk.SLEEPER_L / 2), "SleeperBand")
    for sg in (1.0, -1.0):
        _add(pl, q(sg * rk.RAIL_U - rk.RAIL_HEAD / 2, sg * rk.RAIL_U + rk.RAIL_HEAD / 2), "Rail", rk.RAIL_H)
    ports(pl)
    sink = RailSink(T, (b[0], b[1]), remap=TUBE_REMAP)
    pl.build(sink)
    # vault and walls
    pv = kit.Plan(xf=lambda x, y, z: (x, y, surf.h(x, y) + min(rk.vault_z(dw(x, y)), cap(x, y))), skirt=0.0)
    pv.prepare = prep
    for u0, u1 in zip(rk.VAULT_U, rk.VAULT_U[1:]):
        _add(pv, q(u0, u1), "TunnelVault")
    _add(pv, fill, "TunnelVault")
    _add(pv, plats, "TunnelVault")
    ports(pv)
    pv.build(rk.Flip(sink))
    for P, Q, _z in pv.boundary:
        # a wall stands where the envelope ends, not in a seam between two strips of the vault
        l = math.dist(P, Q)
        if l < 1e-6 or env.contains(shapely.Point((P[0] + Q[0]) / 2 + (Q[1] - P[1]) / l * 0.08, (P[1] + Q[1]) / 2 - (Q[0] - P[0]) / l * 0.08)):
            continue
        if zone is not None and zone.contains(shapely.Point((P[0] + Q[0]) / 2, (P[1] + Q[1]) / 2)):
            continue
        if plats and st.open_near(((P[0] + Q[0]) / 2, (P[1] + Q[1]) / 2), (surf.h(*P) + surf.h(*Q)) / 2, rk.PLAT_EDGE + 0.4):
            continue                      # a covered platform's edge at a track in the open
        hp, hq = surf.h(*P), surf.h(*Q)
        sink.wall((Q[0], Q[1], hq + rk.TUN_WALL_H), (Q[0], Q[1], hq), (P[0], P[1], hp), (P[0], P[1], hp + rk.TUN_WALL_H),
                  "TunnelWall", 0.0, math.dist(P, Q))
    sink.flush()
    # where the tube lies in the terrain surface: its shell with a lid
    hooded = np.array([i for i in mine if hood_seg[i]], dtype=int)
    if len(hooded) == 0:
        return
    o = a + rk.TUN_SHELL

    def lid(x, y, z):
        base = surf.h(x, y)
        if z < -0.01:
            return (x, y, base + z)
        under = base + cap(x, y) + rk.TUN_SHELL - 0.25          # below the bed of a track passing over
        top = min(base + rk.shell_z(dw(x, y)), under)
        t = terrain.sample(x, y, True) if terrain is not None else float("nan")
        return (x, y, min(max(top, t - 0.3), under) if t == t else top)

    ph = kit.Plan(xf=lid, skirt=1.0, skirt_mat="Concrete")
    ph.prepare = prep
    us = [-o] + [u for u in rk.VAULT_U if abs(u) < a - 1e-6] + [o]
    for u0, u1 in zip(us, us[1:]):
        _add(ph, _clip_quads(S.quads(hooded, u0, u1), box, b), "Earth")
    _add(ph, _rings(shapely.intersection(_closed(S.quads(hooded, -o, o))[1], box), 1e-4), "Earth")
    ports(ph)
    # the hood ends across the tube where the cover begins: no wall there
    hs = set(hooded.tolist())
    for i in hooded:
        for end, P_, n_ in ((0, S.A[i], S.nA[i]), (1, S.B[i], S.nB[i])):
            nb = i - 1 if end == 0 else i + 1
            if 0 <= nb < S.n and S.tid[nb] == S.tid[i] and nb not in hs:
                ph.port(tuple(P_ - n_ * (o + 0.4)), tuple(P_ + n_ * (o + 0.4)))
    hsink = RailSink(T, (b[0], b[1]), remap=HOOD_REMAP)
    ph.build(hsink)
    hsink.flush()


# ── tunnels: hoods, mouths, portals, terrain cut-outs ───────────────────────
def tube_hoods(net, S, terrain):
    """Per segment: the tube lies in the terrain surface there (its shell is
    drawn and the terrain cut out)."""
    hood_seg = np.zeros(S.n, dtype=bool)
    top = rk.TUN_WALL_H + rk.TUN_RISE + rk.TUN_SHELL
    for t in net.tracks.values():
        if t.mode != TUBE or t.id not in S.first:
            continue
        n = len(t.p)
        shallow = np.zeros(n, dtype=bool)
        for k in range(n):
            g = float("inf")
            if terrain is not None:
                for off in (-rk.TUN_HALF - 1.0, 0.0, rk.TUN_HALF + 1.0):
                    q = t.p[k] + t.nl[k] * off
                    h = terrain.sample(float(q[0]), float(q[1]), True)
                    if h == h:
                        g = min(g, h)
            shallow[k] = g < t.z[k] + top + HOOD_COVER_M
        for end, ref in ((0, t.a), (1, t.b)):
            if net.mouth.get((t.id, end)):
                d = t.s if end == 0 else t.s[-1] - t.s
                shallow |= d < HOOD_PORTAL_M
        idx = np.flatnonzero(shallow)
        if len(idx):
            lo = np.searchsorted(t.s[idx], t.s - HOOD_REACH_M, side="left")
            hi = np.searchsorted(t.s[idx], t.s + HOOD_REACH_M, side="right")
            shallow = hi > lo
        t.hood = shallow
    # tubes side by side have one shell: where one is hooded the other is too
    tubes = [t for t in net.tracks.values() if hasattr(t, "hood")]
    if tubes:
        P = np.vstack([t.p for t in tubes])
        Z = np.concatenate([t.z for t in tubes])
        H = np.concatenate([t.hood for t in tubes])
        prs = cKDTree(P).query_pairs(2 * rk.TUN_HALF + 2 * rk.TUN_SHELL + 0.5, output_type="ndarray")
        prs = prs[np.abs(Z[prs[:, 0]] - Z[prs[:, 1]]) < LEVEL_M] if len(prs) else prs
        for _pass in range(3):
            if len(prs) == 0:
                break
            a, b = prs[:, 0], prs[:, 1]
            H2 = H.copy()
            H2[a[H[b]]] = True
            H2[b[H[a]]] = True
            if (H2 == H).all():
                break
            H = H2
        k = 0
        for t in tubes:
            t.hood = H[k:k + len(t.p)]
            k += len(t.p)
    for t in tubes:
        k0, m = S.first[t.id]
        ix = t.kept
        for j in range(m):
            hood_seg[k0 + j] = bool(t.hood[ix[j]] and t.hood[ix[j + 1]])
    return hood_seg


def find_mouths(net):
    """Tube ends that open to the air: {(track, end): True} in net.mouth and
    a list of {p, n (unit left normal), fwd (out of the tube), z, tid}."""
    net.mouth = {}
    out = []
    for t in net.tracks.values():
        if t.mode != TUBE or len(t.p) < 2:
            continue
        for end, ref in ((0, t.a), (1, t.b)):
            legs = [l for l in net.nodes[ref] if l[0] != t.id]
            if not legs or any(net.tracks[l[0]].mode == TUBE for l in legs):
                continue
            i = 0 if end == 0 else len(t.p) - 1
            tang = t.p[1] - t.p[0] if end == 0 else t.p[-1] - t.p[-2]
            tang = tang / max(1e-9, float(np.hypot(*tang)))
            fwd = -tang if end == 0 else tang
            net.mouth[(t.id, end)] = True
            out.append({"p": (float(t.p[i, 0]), float(t.p[i, 1])), "n": (float(t.nl[i, 0]), float(t.nl[i, 1])),
                        "fwd": (float(fwd[0]), float(fwd[1])), "z": float(t.z[i]), "tid": t.id, "ref": ref, "legs": legs})
    return out


def align_mouths(net):
    """Tubes side by side end in one plane. OSM ends them where the mapper
    saw each portal, metres apart, and the longer tube's wall would stand in
    the track that leaves the shorter one: that track's first metres (up to
    the foremost mouth of its group) become tube. Returns how many."""
    done = 0
    for _pass in range(3):
        mouths = find_mouths(net)
        changed = 0
        for g in group_mouths(mouths, Stations(net)):
            for m in g["mouths"]:
                lead = m["lead"]
                if lead < 0.3 or len(m["legs"]) != 1:
                    continue
                tid, end = m["legs"][0]
                t = net.tracks[tid]
                if t.mode != GROUND or len(t.p) < 2:
                    continue
                if t.length < lead + 2.5:
                    if t.length > lead - 2.5:
                        t.mode = TUBE                      # a short piece between the mouth and a switch: all of it
                        changed += 1
                    continue
                _split(net, t, end, lead)
                changed += 1
        done += changed
        if not changed:
            break
    return done


def _split(net, t, end, d):
    """Cut the first d metres off track t at its end 0 / 1: a new tube track
    between t's node there and a new node."""
    s_cut = d if end == 0 else t.length - d
    k = int(np.searchsorted(t.s, s_cut))
    f = (s_cut - t.s[k - 1]) / max(1e-9, t.s[k] - t.s[k - 1])
    mix = lambda v: v[k - 1] + (v[k] - v[k - 1]) * f                      # noqa: E731
    pc, zc, nc = mix(t.p), float(mix(t.z)), mix(t.nl)
    nc = nc / max(1e-9, float(np.hypot(*nc)))
    lo = (np.vstack([t.p[:k], pc]), np.append(t.z[:k], zc), np.vstack([t.nl[:k], nc]))
    hi = (np.vstack([pc, t.p[k:]]), np.append(zc, t.z[k:]), np.vstack([nc, t.nl[k:]]))
    new_ref = min(min(net.nodes), 0) - 1
    nid = max(net.tracks) + 1
    old_ref = t.a if end == 0 else t.b
    piece, rest = (lo, hi) if end == 0 else (hi, lo)
    n = rnet.Track(nid, t.way, old_ref if end == 0 else new_ref, new_ref if end == 0 else old_ref, piece[0])
    n.mode, n.attrs = TUBE, dict(t.attrs)
    for trk, (pp, zz, nn) in ((n, piece), (t, rest)):
        trk.p = trk.raw = pp
        trk.finish()
        trk.z, trk.nl = zz, nn
        trk.zt, trk.zw = zz.copy(), np.ones(len(zz))
    if end == 0:
        t.a = new_ref
    else:
        t.b = new_ref
    net.tracks[nid] = n
    net.nodes[old_ref] = [(nid, end) if l == (t.id, end) else l for l in net.nodes[old_ref]]
    net.nodes[new_ref] = [(nid, 1 - end), (t.id, end)]


def group_mouths(mouths, st):
    """Groups of mouths side by side that share one portal wall:
    [{mouths, fwd, across, us, base, p (the wall's front), wings}]; every
    mouth gets `lead`, the metres from it to the wall's back. A track that
    passes beside a mouth (a line that stays in the open, a tube that ends
    further on) keeps its clearance: the wing ends before it, and mouths
    with such a track between them get a wall each."""
    left = list(mouths)
    a = rk.TUN_HALF
    out = []
    while left:
        ref = left.pop(0)
        grp = [ref]
        for m in list(left):
            if math.dist(m["p"], ref["p"]) < 16.0 and m["fwd"][0] * ref["fwd"][0] + m["fwd"][1] * ref["fwd"][1] > 0.8 \
                    and abs(m["z"] - ref["z"]) < 1.5:
                grp.append(m)
                left.remove(m)
        fwd = ref["fwd"]
        across = (-fwd[1], fwd[0])
        while True:
            us = [(m["p"][0] - ref["p"][0]) * across[0] + (m["p"][1] - ref["p"][1]) * across[1] for m in grp]
            # the wall stands in front of the lining, at the foremost mouth
            along = [(m["p"][0] - ref["p"][0]) * fwd[0] + (m["p"][1] - ref["p"][1]) * fwd[1] for m in grp]
            ahead = max(along)
            base = min(m["z"] for m in grp)
            mid = ahead + rk.TUN_PORTAL_T / 2
            c = (ref["p"][0] + fwd[0] * mid, ref["p"][1] + fwd[1] * mid)
            near = np.array(st.tree.query_ball_point(c, max(abs(u) for u in us) + a + rk.TUN_WING + CLEAR_M + 2.0), dtype=int)
            near = near[(st.mode[near] != TUBE) & (st.Z[near] > base - 3.0) & (st.Z[near] < base + 14.0)] if len(near) else near
            rel = st.P[near] - np.array(ref["p"]) if len(near) else np.zeros((0, 2))
            al = rel @ np.array(fwd) - mid
            pu = (rel @ np.array(across))[np.abs(al) < rk.TUN_PORTAL_T / 2 + 1.0]
            pu = pu[np.array([min(abs(u - v) for v in us) > 1.2 for u in pu], dtype=bool)] if len(pu) else pu
            lo = max((float(u) for u in pu if min(us) < u < 0.0), default=None)
            hi = min((float(u) for u in pu if 0.0 < u < max(us)), default=None)
            if lo is None and hi is None:
                break
            keep = [m for m, u in zip(grp, us) if (lo is None or u > lo) and (hi is None or u < hi)]
            left = [m for m in grp if m not in keep] + left
            grp = keep
        for m, al_m in zip(grp, along):
            m["lead"] = ahead - al_m
        d0 = min((min(us) - float(u) for u in pu if u < min(us)), default=float("inf"))
        d1 = min((float(u) - max(us) for u in pu if u > max(us)), default=float("inf"))
        out.append({"mouths": grp, "fwd": fwd, "across": across, "us": us, "base": base,
                    "p": (ref["p"][0] + fwd[0] * (ahead + rk.TUN_PORTAL_T), ref["p"][1] + fwd[1] * (ahead + rk.TUN_PORTAL_T)),
                    "wings": tuple(max(0.3, min(rk.TUN_WING, d - a - CLEAR_M)) for d in (d0, d1))})
    return out


def emit_portals(T, groups, terrain):
    sink = RailSink(T)
    for g in groups:
        def top_fn(u, p=g["p"], across=g["across"], fwd=g["fwd"], base=g["base"]):
            if terrain is None:
                return 0.0
            h = terrain.sample(p[0] + across[0] * u - fwd[0] * 1.5, p[1] + across[1] * u - fwd[1] * 1.5)
            return min((h - base + 0.4) if h == h else 0.0, rk.TUN_WALL_H + rk.TUN_RISE + 9.0)

        rk.portal_wall(sink, g["p"], g["across"], g["fwd"], g["us"], g["base"], top_fn=top_fn, wings=g["wings"])
    sink.flush()
    return len(groups)


def terrain_holes(net, T):
    half = rk.TUN_HALF + rk.TUN_SHELL + 0.2
    tl = float(TILE)
    for t in net.tracks.values():
        if t.mode != TUBE or not hasattr(t, "hood"):
            continue
        for a, b in _runs(t.hood):
            ks = [a + k for k in remit._dp(t.p[a:b + 1], 0.3)]
            for u, v in zip(ks, ks[1:]):
                p, q = t.p[u], t.p[v]
                d = (q - p) / max(1e-6, math.hypot(*(q - p)))
                p2 = p - d * (0.6 if u != ks[0] else 0.0)
                q2 = q + d * (0.6 if v != ks[-1] else 0.0)
                T.holes.append([round(float(p2[0]), 2), round(float(p2[1]), 2), round(float(q2[0]), 2), round(float(q2[1]), 2), round(half, 2)])
        # a terrain tile's skirt hangs into a tube that passes under its edge
        to_line = np.minimum(np.abs(t.p[:, 0] - np.round(t.p[:, 0] / tl) * tl), np.abs(t.p[:, 1] - np.round(t.p[:, 1] / tl) * tl))
        near = to_line < half + 4.0
        near[1:] |= near[:-1].copy()
        near[:-1] |= near[1:].copy()
        for a, b in _runs(near):
            if b <= a:
                continue
            ks = [a + k for k in remit._dp(t.p[a:b + 1], 0.3)]
            for u, v in zip(ks, ks[1:]):
                p, q = t.p[u], t.p[v]
                d = (q - p) / max(1e-6, math.hypot(*(q - p)))
                p2, q2 = p - d * 0.6, q + d * 0.6
                T.holes.append([round(float(p2[0]), 2), round(float(p2[1]), 2), round(float(q2[0]), 2), round(float(q2[1]), 2), -round(half + 0.8, 2)])


def _runs(mask):
    out, i, n = [], 0, len(mask)
    while i < n:
        if mask[i]:
            j = i
            while j + 1 < n and mask[j + 1]:
                j += 1
            out.append((i, j))
            i = j + 1
        else:
            i += 1
    return out


# ── chains: catenary and bridges ────────────────────────────────────────────
class Chain:
    def __init__(self, net, ch):
        P, Z, M, TID, N = [], [], [], [], []
        for k, (tid, rev) in enumerate(ch):
            t = net.tracks[tid]
            sl = slice(None, None, -1) if rev else slice(None)
            p, z, nl = t.p[sl], t.z[sl], (t.nl[sl] * (-1.0 if rev else 1.0))
            if k:
                p, z, nl = p[1:], z[1:], nl[1:]
            P.append(p); Z.append(z); N.append(nl)
            M.append(np.full(len(p), t.mode)); TID.append(np.full(len(p), tid))
        self.p, self.z, self.nl = np.vstack(P), np.concatenate(Z), np.vstack(N)
        self.mode, self.tid = np.concatenate(M), np.concatenate(TID)
        self.s = np.concatenate(([0.0], np.cumsum(np.hypot(*np.diff(self.p, axis=0).T)))) if len(self.p) > 1 else np.zeros(1)
        self.tids = {tid for tid, _r in ch}
        self.electrified = sum(net.tracks[tid].length for tid, _r in ch if net.tracks[tid].attrs["electrified"]) > 0.5 * self.s[-1]
        self.service = net.tracks[ch[0][0]].attrs["service"]
        # the line ends here (no other track at the node): the wires need a post
        t0, r0 = ch[0]
        t1, r1 = ch[-1]
        ref0 = net.tracks[t0].b if r0 else net.tracks[t0].a
        ref1 = net.tracks[t1].a if r1 else net.tracks[t1].b
        self.dead = (len(net.nodes[ref0]) == 1, len(net.nodes[ref1]) == 1)


class Stations:
    """Every track as points a metre apart, to ask what is near a point."""

    def __init__(self, net, step=1.0):
        P, Z, tid, mode = [], [], [], []
        for t in net.tracks.values():
            n = max(1, int(math.ceil(t.s[-1] / step))) if len(t.p) > 1 else 0
            if n == 0:
                P.append(t.p[:1]); Z.append(t.z[:1])
            else:
                at = np.linspace(0.0, t.s[-1], n + 1)
                P.append(np.column_stack([np.interp(at, t.s, t.p[:, 0]), np.interp(at, t.s, t.p[:, 1])]))
                Z.append(np.interp(at, t.s, t.z))
            tid.append(np.full(len(P[-1]), t.id)); mode.append(np.full(len(P[-1]), t.mode))
        self.P, self.Z = np.vstack(P), np.concatenate(Z)
        self.tid, self.mode = np.concatenate(tid), np.concatenate(mode)
        self.tree = cKDTree(self.P)

    def low_dist(self, q, z, reach):
        """Distance from q to the nearest track that lies lower than z (in the
        open, or in a tube just under the surface)."""
        near = np.array(self.tree.query_ball_point(q, reach), dtype=int)
        if len(near):
            near = near[(self.Z[near] < z - 1.0) & ((self.mode[near] != TUBE) | (self.Z[near] > z - 9.0))]
        if len(near) == 0:
            return float("inf")
        return float(np.hypot(self.P[near, 0] - q[0], self.P[near, 1] - q[1]).min())

    def open_near(self, q, z, r):
        """A track in the open at about the height z passes within r of q."""
        near = np.array(self.tree.query_ball_point(q, r), dtype=int)
        return bool(len(near) and ((self.mode[near] != TUBE) & (np.abs(self.Z[near] - z) < 2.0)).any())

    def over(self, Q, zb, r):
        """Per point of Q (heights zb): the sleeper top of the lowest track in
        the open that passes within r above it, else inf."""
        out = np.full(len(Q), np.inf)
        for k, near in enumerate(self.tree.query_ball_point(Q, r)):
            if near:
                near = np.array(near)
                zz = self.Z[near][(self.mode[near] != TUBE) & (self.Z[near] > zb[k] + 2.5)]
                if len(zz):
                    out[k] = float(zz.min())
        return out

    def blocked(self, q, z, r, skip=()):
        for i in self.tree.query_ball_point(q, r):
            if self.tid[i] in skip or self.mode[i] == TUBE or abs(self.Z[i] - z) > 3.0:
                continue
            return True
        return False

    def sides(self, p, nl, z, skip, reach=7.0):
        """(tracks on the left, tracks on the right) near p."""
        l = r = 0
        for i in self.tree.query_ball_point(p, reach):
            if self.tid[i] in skip or self.mode[i] == TUBE or abs(self.Z[i] - z) > 3.0:
                continue
            if float(np.dot(self.P[i] - p, nl)) > 0:
                l += 1
            else:
                r += 1
        return l, r


def _supports(c, max_span=rk.MAST_SPAN, tol=0.35):
    """Station indices of the catenary's supports: as far apart as the wire's
    chord stays within `tol` of the track axis (shorter spans in curves)."""
    n = len(c.p)
    out = [0]
    i = 0
    while i < n - 1:
        j = i + 1
        while j + 1 < n and c.s[j + 1] - c.s[i] <= max_span:
            a, b = c.p[i], c.p[j + 1]
            d = b - a
            l = max(1e-9, float(np.hypot(*d)))
            dev = np.abs((c.p[i + 1:j + 1, 0] - a[0]) * d[1] - (c.p[i + 1:j + 1, 1] - a[1]) * d[0]) / l
            if dev.max() > tol:
                break
            j += 1
        out.append(j)
        i = j
    return out


def emit_catenary(T, net, chs, st, stats):
    sink = RailSink(T)
    beams = []                      # gantry beams already standing: (a, b)
    masts = gantries = spans = posts = 0
    order = sorted(chs, key=lambda c: (c.service != "", -c.s[-1]))
    for c in order:
        if not c.electrified or len(c.p) < 2 or c.s[-1] < 8.0:
            continue
        sup = _supports(c)
        pts = []
        for k, i in enumerate(sup):
            p, nl, z, md = c.p[i], c.nl[i], float(c.z[i]), int(c.mode[i])
            stg = rk.STAGGER if k % 2 == 0 else -rk.STAGGER
            wire_pt = (float(p[0] + nl[0] * stg), float(p[1] + nl[1] * stg), z)
            end = k in (0, len(sup) - 1)
            if end and md != TUBE and c.dead[0 if k == 0 else 1] and len(c.p) >= 2:
                # the end of the line: a post beyond the track's end takes the wires
                out = (c.p[0] - c.p[1]) if k == 0 else (c.p[-1] - c.p[-2])
                out = out / max(1e-9, float(np.hypot(*out)))
                q = p + out * 4.0
                pts.append(rk.anchor_post(sink, (float(q[0]), float(q[1]), z), (float(out[0]), float(out[1]))))
                posts += 1
                continue
            if md == TUBE or (end and len(sup) > 2) or c.s[-1] < 20.0:
                pts.append(wire_pt)
                continue
            reach = rk.DECK_HALF - 0.13 if md == DECK else rk.MAST_OFF
            free = {sd: not st.blocked(p + nl * sd * reach, z, 2.3, c.tids) for sd in (1.0, -1.0)}
            l, r = st.sides(p, nl, z, c.tids)
            side = None
            if free[1.0] and free[-1.0]:
                side = 1.0 if l <= r else -1.0
            elif free[1.0] or free[-1.0]:
                side = 1.0 if free[1.0] else -1.0
            if side is not None:
                base = (float(p[0] + nl[0] * side * reach), float(p[1] + nl[1] * side * reach), z)
                pts.append(rk.mast(sink, base, (float(-nl[0] * side), float(-nl[1] * side)), reach, rk.SYS_H, -stg * side, foot=md != DECK))
                masts += 1
                continue
            pts.append(wire_pt)
            if any(_seg_dist(p, a, b) < 22.0 for a, b in beams):
                continue
            ends = []
            for sd in (1.0, -1.0):
                found = None
                for rr in np.arange(3.0, 26.0, 0.5):
                    q = p + nl * sd * rr
                    if not st.blocked(q, z, 2.5):
                        found = q
                        break
                ends.append(found)
            if ends[0] is None or ends[1] is None:
                continue
            a, b = ends
            under = {}
            m = max(2, int(math.dist(a, b) / 1.0))
            for f in np.linspace(0.0, 1.0, m + 1):
                q = a + (b - a) * f
                for i2 in st.tree.query_ball_point(q, 2.6):
                    if st.mode[i2] == TUBE or abs(st.Z[i2] - z) > 3.0:
                        continue
                    d2 = _seg_dist(st.P[i2], a, b)
                    if st.tid[i2] not in under or d2 < under[st.tid[i2]][0]:
                        under[st.tid[i2]] = (d2, i2)
            tr = []
            for d2, i2 in under.values():
                q = st.P[i2]
                f = float(np.dot(q - a, b - a) / max(1e-9, np.dot(b - a, b - a)))
                q = a + (b - a) * max(0.0, min(1.0, f))
                tr.append((float(q[0]), float(q[1]), float(st.Z[i2])))
            rk.portal(sink, (float(a[0]), float(a[1]), z), (float(b[0]), float(b[1]), z), tracks=tr)
            beams.append((a, b))
            gantries += 1
        for a, b, i, j in zip(pts, pts[1:], sup, sup[1:]):
            tube = c.mode[i] == TUBE or c.mode[j] == TUBE
            rk.wires(sink, a, b, rk.SYS_H_TUNNEL if tube else rk.SYS_H, droppers=0 if tube else 2)
            spans += 1
        if len(sink.tris) > 200000:
            sink.flush()
    sink.flush()
    stats.update(masts=masts, gantries=gantries, wire_spans=spans, end_posts=posts)


def _seg_dist(p, a, b):
    d = b - a
    l2 = float(np.dot(d, d))
    t = 0.0 if l2 < 1e-9 else max(0.0, min(1.0, float(np.dot(p - a, d)) / l2))
    return float(np.hypot(*(p - (a + d * t))))


def emit_bridges(T, net, chs, st, terrain, stats):
    """Piers, arches and abutments under the decks."""
    sink = RailSink(T)
    runs = []
    for c in chs:
        for a, b in _runs(c.mode == DECK):
            if b - a < 1:
                continue
            tids = set(c.tid[a:b + 1].tolist())
            runs.append({"p": c.p[a:b + 1], "z": c.z[a:b + 1], "L": float(c.s[b] - c.s[a]),
                         "stone": all(net.tracks[t].attrs["viaduct"] or net.tracks[t].attrs["structure"] == "arch" for t in tids),
                         "truss": any(net.tracks[t].attrs["structure"] == "truss" for t in tids)})
    runs.sort(key=lambda r: -r["L"])
    used = [False] * len(runs)
    piers = arch = moved = 0

    def ground(x, y, fallback):
        h = terrain.sample(x, y) if terrain is not None else float("nan")
        return h if h == h else fallback

    for i, r in enumerate(runs):
        if used[i]:
            continue
        used[i] = True
        path = rk.Path(r["p"])
        offs = [0.0]
        for j in range(i + 1, len(runs)):
            if used[j]:
                continue
            o = runs[j]
            mid = o["p"][len(o["p"]) // 2]
            s, u, d = path.project(mid)
            if d < 14.0 and 0.0 < s < path.length and abs(float(o["z"][len(o["z"]) // 2]) - float(np.interp(s, path.cum, r["z"]))) < 1.5:
                used[j] = True
                us = [path.project(q)[1] for q in o["p"][::max(1, len(o["p"]) // 6)]]
                offs += [min(us), max(us)]
        L = path.length
        if L < 14.0:
            continue
        uL, uR = max(offs) + rk.DECK_HALF, min(offs) - rk.DECK_HALF
        um = (uL + uR) / 2.0
        zs = [float(v) for v in r["z"]]
        xf = rk.path_xf(path, zs)
        zmid = float(np.interp(L / 2, path.cum, r["z"]))
        if r["truss"]:
            rk.truss(sink, lambda s, u, v: xf(s, um + u, v), 0.0, L, (uL - uR) / 2 + 0.3)
            continue
        if r["stone"]:
            n = max(1, int(round(L / rk.ARCH_SPAN)))
            below = _below(st, path, r, uL, uR, CLEAR_M + rk.ARCH_PIER / 2)
            cuts = _pier_stations(L, L / n, below)
            high = {k for k, (c0, c1) in enumerate(zip(cuts, cuts[1:])) if any(lo < c1 and hi > c0 for lo, hi in below)}
            rk.arches(sink, xf, 0.0, L, uL, uR, -rk.ARCH_DECK, lambda x, y: ground(x, y, zmid - 6.0), span=L / n, cuts=cuts, high=high)
            arch += len(cuts) - 1
            moved += bool(high)
            continue
        depth = rk.DECK_DEPTH
        for s_at in (0.5, L - 0.5):                 # abutments
            x, y, nx, ny = path.at(s_at)
            z = float(np.interp(s_at, path.cum, r["z"]))
            g = ground(x, y, z - 3.0)
            if z - depth - g > 0.8:
                rk.block(sink, (x + nx * um, y + ny * um), (nx, ny), (uL - uR) / 2 - 0.3, 0.5, g - 1.5, z - depth + 0.02, "ConcreteDark", top=False)
        if L > 1.5 * PIER_EVERY_M:
            below = _below(st, path, r, uL, uR, CLEAR_M + 0.6)
            n = int(round(L / PIER_EVERY_M))
            for k in range(1, n):
                s_at = L * k / n
                x, y, nx, ny = path.at(s_at)
                c = (x + nx * um, y + ny * um)
                z = float(np.interp(s_at, path.cum, r["z"]))
                g = ground(c[0], c[1], z - 6.0)
                if z - depth - g < 2.5:
                    continue
                if any(lo <= s_at <= hi for lo, hi in below):
                    continue
                rk.pier(sink, c, (nx, ny), (uL - uR) / 2 - 0.6, z - depth + 0.02, g - 1.5)
                piers += 1
    sink.flush()
    stats.update(bridges=len(runs), piers=piers, arches=arch, viaducts_over_tracks=int(moved))


def _below(st, path, r, uL, uR, clear):
    """Stretches [(s0, s1)] of a deck's path where a pier across it (from uR
    to uL) would stand within `clear` of a track that passes below."""
    p, cum = np.asarray(r["p"], dtype=float), np.asarray(path.cum, dtype=float)
    half = max(abs(uL), abs(uR)) + clear
    near = sorted({i for ii in st.tree.query_ball_point(p, half + 3.0) for i in ii})
    if not near:
        return []
    near = np.array(near)
    near = near[st.mode[near] != TUBE]
    if len(near) == 0:
        return []
    _d, j = cKDTree(p).query(st.P[near])
    tg = np.gradient(p, axis=0)
    tg = tg / np.maximum(1e-9, np.hypot(tg[:, 0], tg[:, 1]))[:, None]
    rel = st.P[near] - p[j]
    s = cum[j] + (rel * tg[j]).sum(axis=1)
    u = rel[:, 0] * -tg[j, 1] + rel[:, 1] * tg[j, 0]
    sel = (st.Z[near] < np.asarray(r["z"])[j] - 4.0) & (u > uR - clear) & (u < uL + clear) & (s > -clear) & (s < cum[-1] + clear)
    out = []
    for v in np.sort(s[sel]):
        if out and v - clear <= out[-1][1]:
            out[-1][1] = v + clear
        else:
            out.append([v - clear, v + clear])
    return [(float(a), float(b)) for a, b in out]


def _pier_stations(L, span, blocked):
    """Stations of a viaduct's piers from 0 to L: every `span`, moved to the
    edge of a blocked stretch where one would stand in it (the arch over the
    tracks below is as wide as they need)."""
    blocked = [(a, b) for a, b in blocked if b > 0.4 * span and a < L - 0.4 * span]
    if not blocked:
        n = max(1, int(round(L / span)))
        return [L * k / n for k in range(n + 1)]
    cuts, at = [0.0], 0.0
    while L - at > 1.5 * span:
        nxt = at + span
        for lo, hi in blocked:
            if lo < nxt < hi:
                nxt = lo if lo - at >= 0.45 * span else hi
                break
        if nxt > L - 0.45 * span:
            break
        cuts.append(nxt)
        at = nxt
    return cuts + [L]


# ── props, roofs, buildings ─────────────────────────────────────────────────
def emit_props(T, net, st, stats):
    sink = RailSink(T)
    sig = buf = 0
    for ref, nd in net.node_info.items():
        kind = nd["kind"]
        if kind not in ("signal", "buffer_stop"):
            continue
        pos = np.array(nd["pos"])
        d, i = st.tree.query(pos)
        if d > 3.0 or st.mode[i] == TUBE:
            continue
        t = net.tracks[int(st.tid[i])]
        k = int(np.argmin(np.hypot(t.p[:, 0] - pos[0], t.p[:, 1] - pos[1])))
        nl = t.nl[k]
        tang = np.array([nl[1], -nl[0]])
        z = float(t.z[k])
        if kind == "buffer_stop":
            out = -tang if k < len(t.p) / 2 else tang
            base = t.p[k] - out * 2.0
            rk.buffer_stop(sink, (float(base[0]), float(base[1]), z), (float(out[0]), float(out[1])))
            buf += 1
            continue
        if nd["signal"] in ("", "distant"):
            continue
        if nd["dir"] == "backward":
            tang, nl = -tang, -nl
        for sd in (1.0, -1.0):                      # left of the travel direction first
            q = t.p[k] + nl * sd * 2.5
            if not st.blocked(q, z, 1.9, (t.id,)):
                fn = rk.signal_dwarf if nd["signal"] == "minor" else rk.signal_main
                fn(sink, (float(q[0]), float(q[1]), z), (float(tang[0]), float(tang[1])))
                sig += 1
                break
    sink.flush()
    stats.update(signals=sig, buffer_stops=buf)


def emit_buildings(T, net, data, ext, st, stats):
    """Platform roofs (OSM building=roof over a platform) and station
    buildings: generic, from the footprint."""
    P = ext.plat[0]
    if P is None:
        return
    Pb = P.buffer(1.5)
    shapely.prepare(Pb)
    tracks = shapely.union_all(ext.lines[0])
    tb = tracks.buffer(2.0)
    shapely.prepare(tb)
    zone = tracks.buffer(70.0)
    shapely.prepare(zone)
    sink = RailSink(T)
    roofs = halls = houses = 0
    for bd in data["buildings"]:
        pts = np.array(bd["pts"])
        if len(pts) < 4:
            continue
        g = shapely.Polygon(pts)
        if not g.is_valid or g.area < 6.0 or not shapely.intersects(zone, g):
            continue
        c = g.representative_point()
        d, i = st.tree.query((c.x, c.y))
        zb = float(st.Z[i])
        ring = np.asarray(g.exterior.coords)[:-1]
        over_track = shapely.intersects(tb, g) and g.intersection(tb).area > 0.15 * g.area
        canopy = bd["kind"] == "roof" and shapely.intersects(Pb, g)
        if over_track and not shapely.intersects(Pb, g):
            continue        # over tracks but at no platform (a relief shaft over a tunnel, a loading plant): nothing to stand on
        if over_track or canopy:
            # a hall over the tracks clears the catenary; a platform roof stands beside it
            if over_track:
                top, thick = zb + max(bd["height"], rk.WIRE_Z + rk.SYS_H + 1.6), 0.5
            else:
                top, thick = zb + (bd["height"] if 3.0 < bd["height"] < 9.0 else rk.CANOPY_Z + rk.CANOPY_T), rk.CANOPY_T
            rk.slab(sink, ring, top, thick, "Roof")
            stand = shapely.intersection(g, P).buffer(-0.9)
            if not stand.is_empty:
                rc = np.asarray(g.minimum_rotated_rectangle.exterior.coords)[:4]
                e0, e1 = rc[1] - rc[0], rc[2] - rc[1]
                if np.hypot(*e0) >= np.hypot(*e1):
                    o, long_, short = rc[0], e0, e1
                else:
                    o, long_, short = rc[1], e1, -e0
                Ll, Ls = float(np.hypot(*long_)), float(np.hypot(*short))
                nl_ = max(1, int(round(Ll / 12.0)))
                rows = (0.5,) if Ls < 9.0 else (0.25, 0.75)
                for a in range(nl_ + 1):
                    for f in rows:
                        q = o + long_ * ((a + 0.5) / (nl_ + 1)) + short * f
                        if stand.contains(shapely.Point(q)):
                            rk.column(sink, (float(q[0]), float(q[1]), zb + rk.PLAT_Z), top - thick + 0.02, 0.13, "MetalDark")
            if over_track:
                halls += 1
            else:
                roofs += 1
            continue
        if bd["kind"] != "station" or d > 40.0:
            continue
        h = bd["height"] if bd["height"] > 2.5 else (bd["levels"] * 3.3 if bd["levels"] > 0 else 8.5)
        pl = kit.Plan(xf=lambda x, y, z, zt=zb + h: (x, y, zt + z), skirt=h + 1.2, skirt_mat="Wall")
        pl.poly(ring, "RoofFlat", 0.35)
        for r in _rings(g.buffer(-0.35), 2.0):
            pl.poly(r, "RoofFlat", 0.0)
        pl.build(sink)
        houses += 1
    sink.flush()
    stats.update(platform_roofs=roofs, halls=halls, station_buildings=houses)


# ── everything ──────────────────────────────────────────────────────────────
def emit(net, data, terrain=None, box=None, progress=None):
    """Tiles of the whole net (or of the cells touching `box`)."""
    T = remit.Tiles()
    net.stats["mouths_aligned"] = align_mouths(net)
    fix_end_normals(net)
    net.stats["tubes_under_a_track"] = mark_under(net, Stations(net))
    S = Segs(net)
    S.stone = np.array([bool(net.tracks[int(t)].attrs["viaduct"]) for t in S.tid])
    mouths = find_mouths(net)
    ext = Extras(net, data, mouths)
    hood_seg = tube_hoods(net, S, terrain)
    st = Stations(net)
    groups = group_mouths(mouths, st)
    keys = sorted(set(S.cells_own) | _plat_cells(ext))
    if box is not None:
        keys = [k for k in keys if k[0] * CELL < box[2] and (k[0] + 1) * CELL > box[0] and k[1] * CELL < box[3] and (k[1] + 1) * CELL > box[1]]
    for n, key in enumerate(keys):
        try:
            emit_cell(T, S, ext, terrain, key, hood_seg, mouths, st)
        except Exception as ex:         # one bad cell (128 m) must not stop a country's bake
            net.stats["cells_failed"] = net.stats.get("cells_failed", 0) + 1
            print(f"  cell {key[0] * CELL} {key[1] * CELL} failed: {type(ex).__name__}: {str(ex)[:160]}", flush=True)
        if progress and n % 200 == 0:
            progress(n, len(keys))
    chs = [Chain(net, ch) for ch in rnet.chains(net)]
    if box is not None:
        inb = lambda p: box[0] - 60 <= p[0] <= box[2] + 60 and box[1] - 60 <= p[1] <= box[3] + 60       # noqa: E731
        chs = [c for c in chs if inb(c.p[0]) or inb(c.p[-1]) or inb(c.p[len(c.p) // 2])]
        groups = [g for g in groups if inb(g["mouths"][0]["p"])]
    net.stats["portals"] = emit_portals(T, groups, terrain)
    terrain_holes(net, T)
    emit_bridges(T, net, chs, st, terrain, net.stats)
    emit_catenary(T, net, chs, st, net.stats)
    emit_props(T, net, st, net.stats)
    emit_buildings(T, net, data, ext, st, net.stats)
    net.stats["cells"] = len(keys)
    net.stats["triangles"] = T.tris
    return T


def _plat_cells(ext):
    out = set()
    for cls in (0, 1):
        g = ext.plat[cls]
        if g is None:
            continue
        for part in shapely.get_parts(g):
            x0, y0, x1, y1 = part.bounds
            for cx in range(int(math.floor(x0 / CELL)), int(math.floor(x1 / CELL)) + 1):
                for cy in range(int(math.floor(y0 / CELL)), int(math.floor(y1 / CELL)) + 1):
                    out.add((cx, cy))
    return out
