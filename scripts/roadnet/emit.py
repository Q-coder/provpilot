"""Meshes of the planned network, drawn with the road kit.

Every part (a stretch of an edge, a junction, a roundabout) is a kit `Plan`:
polygons in painter's order, overlaid into ONE surface layer with the paint
cut into the asphalt, kerbs and parapets as height steps (see
scripts/road_kit/kit.py). An edge is drawn straight in (s, u) = (along,
left) from its stations' offsets and bent along its alignment and height
profile; junctions and roundabouts are drawn in plan coordinates about their
centre. Which section a road gets is mapping.py's decision.

Parts meet in ports: both sides take the port's points from the same
cross-section, so the pavement is continuous. What stands outside the
pavement (verge, kerb, sidewalk, guardrail) gives way where another
pavement is near: each side takes half of the gap.
"""
from __future__ import annotations

import math
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import shapely
import shapely.affinity
from shapely.geometry import Point, Polygon
from shapely.ops import unary_union

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import build_world_roads as bwr          # noqa: E402

from . import layout, mapping            # noqa: E402
from .mapping import kit                 # noqa: E402

TILE = bwr.TILE_M
LIFT = bwr.ROAD_LIFT_M
# kit material -> (vertex colour, shader kind). Paint is kind 6 like the
# asphalt: the ground query skips kind 17, and a car must not fall through
# a line that is part of the surface.
K_PAVE, K_CONCRETE, K_GREEN, K_LINE = 6, 7, 16, 17
K_TUN_ROAD, K_TUN_WALL, K_TUN_LAMP, K_TUN_EARTH, K_TUN_SHELL = 18, 19, 20, 21, 22
# the outside of a tube (shell, lid, earth bank) is not pulled towards the camera either
TUBE_MATS = {"Asphalt": "TunAsphalt", "MarkWhite": "TunMark", "MarkYellow": "TunMark",
             "Bank": "TunEarth", "Grass": "TunEarth", "Concrete": "TunShell"}
# Vertex colours are linear (the kit's MAT_DEFS values), asphalt a little
# lighter than in the kit: it is seen in daylight from far above.
MATS = {
    "Asphalt": ((22, 22, 24), K_PAVE),
    "MarkWhite": ((217, 217, 209), K_PAVE),
    "MarkYellow": ((217, 166, 13), K_PAVE),
    "Kerb": ((128, 128, 122), K_PAVE),
    "Sidewalk": ((97, 94, 89), K_PAVE),
    "Grass": (bwr.EMBANKMENT_U8, K_GREEN),
    "Bank": (bwr.EMBANKMENT_U8, K_GREEN),
    "Concrete": ((150, 150, 146), K_CONCRETE),
    "ConcreteDark": ((150, 150, 146), K_CONCRETE),
    # inside a tube: lit by the tunnel's lamps (roads.gdshader 18 - 20);
    # 18 is the roadway the car stands on, whatever terrain lies above
    "TunAsphalt": ((22, 22, 24), K_TUN_ROAD),
    "TunMark": ((217, 217, 209), K_TUN_ROAD),
    "TunnelWalk": ((92, 92, 87), K_TUN_ROAD),
    "TunnelWall": ((153, 156, 148), K_TUN_WALL),
    "TunnelVault": ((41, 41, 41), K_TUN_WALL),
    "TunnelLamp": ((255, 237, 191), K_TUN_LAMP),
    "TunEarth": (bwr.EMBANKMENT_U8, K_TUN_EARTH),
    "TunShell": ((150, 150, 146), K_TUN_SHELL),
    "Metal": ((140, 143, 148), K_LINE),
    "MetalDark": ((56, 59, 64), K_LINE),
}
CHUNK = 40                 # stations per plan
BANK_OUT_M, BANK_DOWN_M = 4.0, 2.6
HOOD_COVER_M = 2.0         # the tube shows (shell, lid, terrain cut-out) where less ground than this lies over it
HOOD_REACH_M = 35.0        # ... and this far along the tube beyond (one terrain pixel)
HOOD_PORTAL_M = 12.0       # always behind a portal
TUBE_BANK_M = 7.0          # earth bank beside a tube that shows
HOOD_LIP_M = 4.0           # bare concrete roof behind a portal, earth beyond
PIER_EVERY_M = 30.0
LEVEL_M = 2.5              # pavements further apart in height do not crowd each other


# ── tiles ───────────────────────────────────────────────────────────────────
class Tiles:
    """Per-tile mesh buffers. A triangle goes into every tile one of its
    corners lies in, so the runtime's per-tile ground query finds it."""

    def __init__(self):
        self.bufs = defaultdict(bwr.MeshBuf)
        self.holes = []            # terrain cut-outs [ae, an, be, bn, half width]
        self.seen = defaultdict(dict)
        self.tris = 0

    def tri(self, pts, nrm, colour, kind, uvs, way=0):
        keys = {(int(math.floor(p[0] / TILE)) * TILE, int(math.floor(p[1] / TILE)) * TILE) for p in pts}
        self.tris += 1
        for key in keys:
            b, seen = self.bufs[key], self.seen[key]
            for p, n, uv in zip(pts, nrm, uvs):
                vk = (round(p[0], 3), round(p[1], 3), round(p[2], 3), round(n[0], 2), round(n[1], 2), round(n[2], 2),
                      colour, kind, round(uv[0], 2), round(uv[1], 2), way)
                i = seen.get(vk)
                if i is None:
                    i = seen[vk] = len(b.v)
                    b.v.append((bwr.CONV_E - p[0], p[2] + LIFT, p[1] - bwr.CONV_N))
                    b.n.append((-n[0], n[2], n[1]))
                    b.c.append((colour[0], colour[1], colour[2], kind))
                    b.uv.append((float(uv[0]), float(uv[1])))
                    b.uv2.append((0.0, 0.0))
                    b.w.append(way)
                b.idx.append(i)


class TileSink(kit.Sink):
    """Collects a part's faces; `flush` gives the upward faces smooth
    normals (one per position) and writes the triangles to the tiles."""

    def __init__(self, T, way=0, remap=None):
        self.T, self.way = T, way
        self.remap = remap or {}
        self.tris = []
        self.uv0 = None

    def face(self, pts, mat, uvs=None):
        if uvs is None:
            if self.uv0 is None:
                self.uv0 = (pts[0][0], pts[0][1])
            uvs = [(p[0] - self.uv0[0], p[1] - self.uv0[1]) for p in pts]
        for i in range(1, len(pts) - 1):
            self.tris.append(((pts[0], pts[i], pts[i + 1]), mat, (uvs[0], uvs[i], uvs[i + 1])))

    def flush(self):
        acc = defaultdict(lambda: [0.0, 0.0, 0.0])
        fn = []
        for (a, b, c), _mat, _uv in self.tris:
            ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
            vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
            n = (uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx)
            l = math.sqrt(n[0] * n[0] + n[1] * n[1] + n[2] * n[2])
            if l < 1e-10:
                fn.append(None)
                continue
            n = (n[0] / l, n[1] / l, n[2] / l)
            fn.append(n)
            if n[2] > 0.7:
                for p in (a, b, c):
                    s = acc[(round(p[0], 3), round(p[1], 3), round(p[2], 3))]
                    s[0] += n[0] * l
                    s[1] += n[1] * l
                    s[2] += n[2] * l
        for (tri, mat, uv), n in zip(self.tris, fn):
            if n is None:
                continue
            if n[2] > 0.7:
                nrm = []
                for p in tri:
                    s = acc[(round(p[0], 3), round(p[1], 3), round(p[2], 3))]
                    l = math.sqrt(s[0] * s[0] + s[1] * s[1] + s[2] * s[2]) or 1.0
                    nrm.append((s[0] / l, s[1] / l, s[2] / l))
            else:
                nrm = (n, n, n)
            colour, kind = MATS[self.remap.get(mat, mat)]
            self.T.tri(tri, nrm, colour, kind, uv, self.way)
        self.tris = []


def emit_banks(sink, plan, xf, out=BANK_OUT_M, down=BANK_DOWN_M, pv=None, own=None):
    """Green bank from the part's outer boundary outwards and down into the
    ground (the terrain corridor meets it). Where another part's pavement
    is near (pv, not this part's `own`), the bank ends short of it."""
    acc = defaultdict(lambda: [0.0, 0.0])
    segs = []
    pos = {}
    for P, Q, z in plan.boundary:
        A, B = xf(P[0], P[1], z - 0.02), xf(Q[0], Q[1], z - 0.02)
        dx, dy = B[0] - A[0], B[1] - A[1]
        l = math.hypot(dx, dy)
        if l < 1e-5:
            continue
        nx, ny = dy / l, -dx / l                  # outside is on the right of A -> B
        ka, kb = (round(A[0], 3), round(A[1], 3)), (round(B[0], 3), round(B[1], 3))
        for k, X in ((ka, A), (kb, B)):
            acc[k][0] += nx
            acc[k][1] += ny
            pos[k] = X
        segs.append((A, B, ka, kb, (nx, ny)))
    room = pv.room(pos, own, out) if pv is not None else {}
    for A, B, ka, kb, n in segs:
        outs = []
        ra, rb = room.get(ka, out), room.get(kb, out)
        if max(ra, rb) < 0.3:
            continue
        for P, k, r in ((A, ka, ra), (B, kb, rb)):
            m = acc[k]
            l = math.hypot(m[0], m[1])
            m = (m[0] / l, m[1] / l) if l > 0.3 else n
            outs.append((P[0] + m[0] * r, P[1] + m[1] * r, P[2] - down * r / out))
        sink.face([A, outs[0], outs[1], B], "Bank", [(0.0, 0.0), (out, 0.0), (out, 1.0), (0.0, 1.0)])


# ── who is near: pavements of all parts ─────────────────────────────────────
def tunnel_runs(e):
    """Mask of stations that are not drawn. Tunnels are tubes now
    (emit_tube): nothing is hidden."""
    return np.zeros(len(e.p), dtype=bool)


class Pavements:
    def __init__(self, net, rails=None):
        polys, owner, zs, tube = [], [], [], []

        def add(pg, own, z, tb=False):
            if not pg.is_valid:
                pg = pg.buffer(0)
            for g in getattr(pg, "geoms", [pg]):
                if g.geom_type == "Polygon" and g.area > 0.05:
                    polys.append(g)
                    owner.append(own)
                    zs.append(z)
                    tube.append(tb)

        for e in net.edges.values():
            if e.dead or not hasattr(e, "z"):
                continue
            L, R = layout.edge_xy(e, e.eL), layout.edge_xy(e, e.eR)
            hide = tunnel_runs(e)
            n = len(e.p)
            for i0 in range(0, n - 1, 12):
                i1 = min(n - 1, i0 + 12)
                if hide[i0:i1 + 1].all():
                    continue
                add(Polygon(np.vstack([L[i0:i1 + 1], R[i0:i1 + 1][::-1]])), ("E", e.id), float(e.z[i0:i1 + 1].mean()),
                    bool(e.tube[i0:i1 + 1].any()))
        for jid, j in net.junctions.items():
            if "z" in j and j.get("poly") is not None and len(j["poly"]) >= 3:
                add(Polygon(j["poly"]), ("J", jid), j["z"], bool(j.get("tube")))
        for rid, rb in net.roundabouts.items():
            if "z" in rb and rb.get("pave") is not None and not rb["pave"].is_empty:
                for g in getattr(rb["pave"], "geoms", [rb["pave"]]):
                    add(Polygon(g.exterior), ("R", rid), rb["z"])
        # the track beds of the railways: a verge or a bank ends before them like before another road
        self.road_m2 = float(sum(p.area for p in polys))
        if rails:
            from . import rails as railways
            for k, (g, z) in enumerate(railways.beds(rails)):
                add(g, ("T", k), z)
        self.polys = np.array(polys, dtype=object)
        self.owner, self.zs = owner, np.array(zs)
        self.tube = tube
        self.tree = shapely.STRtree(self.polys) if len(polys) else None

    def room(self, pos, own, reach, above=1.0, gap=0.15, below=6.0):
        """{key: metres} for points {key: (x, y, z)}: how far a bank may go
        out from each before it meets another part's pavement (not `own`,
        not one lying more than `above` over or `below` under the point), at
        most `reach`."""
        if self.tree is None or not pos:
            return {}
        keys = list(pos)
        pts = shapely.points([(pos[k][0], pos[k][1]) for k in keys])
        si, pi = self.tree.query(pts, predicate="dwithin", distance=reach)
        out = {}
        if len(si):
            d = shapely.distance(pts[si], self.polys[pi])
            for a, b, dd in zip(si, pi, d):
                # a tube is its vault and shell too: a bank over it must not dip into it
                if self.owner[b] == own or not (-max(below, 12.0 if self.tube[b] else 0.0) <= self.zs[b] - pos[keys[a]][2] <= above):
                    continue
                k = keys[a]
                out[k] = min(out.get(k, reach), max(0.0, float(dd) - gap))
        return out

    def near(self, geom, own, z, reach=0.0):
        """Other parts' pavements at about height z that touch geom (+ reach)."""
        if self.tree is None:
            return []
        q = geom.buffer(reach) if reach > 0 else geom
        return [self.polys[k] for k in self.tree.query(q, predicate="intersects")
                if self.owner[k] != own and abs(self.zs[k] - z) < LEVEL_M]


def overlap_m2(pv):
    """Pavement of different parts lying on top of each other at the same
    level (m2): 0 when every part fits. What is left are layout cases the
    planner does not solve yet (docs/ROAD_PARTS.md, Open)."""
    if pv.tree is None:
        return 0.0
    tot = 0.0
    si, pi = pv.tree.query(pv.polys, predicate="intersects")
    for a, b in zip(si, pi):
        if a < b and pv.owner[a] != pv.owner[b] and abs(pv.zs[a] - pv.zs[b]) < 1.0 and "T" not in (pv.owner[a][0], pv.owner[b][0]):
            ar = pv.polys[a].intersection(pv.polys[b]).area
            if ar > 0.05:
                tot += ar
    return tot


def clearance(net, pv):
    """e.use = (left, right): per station, how much of the section's outside
    (verge, kerb, sidewalk) there is room for: half the gap to the next
    pavement at the same level."""
    for e in net.edges.values():
        if e.dead or not hasattr(e, "z"):
            continue
        n = len(e.p)
        use = []
        for side, off in ((-1.0, e.eL), (1.0, e.eR)):
            W = np.array([mapping.section(int(k))["out_w"][0 if side < 0 else 1] for k in e.sec])
            if e.bridge.any():
                W = np.maximum(W, 0.8)
            base = e.p + e.nr * off[:, None]
            nrm = e.nr * side
            u = W.copy()
            if pv.tree is not None:
                reach = W + 0.4
                a, b = base + nrm * 0.06, base + nrm * reach[:, None]
                segs = shapely.linestrings(np.stack([a, b], axis=1))
                si, pi = pv.tree.query(segs, predicate="intersects")
                for s_i, p_i in zip(si, pi):
                    if pv.owner[p_i] == ("E", e.id) or abs(pv.zs[p_i] - e.z[s_i]) > LEVEL_M:
                        continue
                    d = shapely.distance(shapely.points(base[s_i]), pv.polys[p_i])
                    u[s_i] = min(u[s_i], max(0.0, d / 2.0))
            use.append(u)
        e.use = (use[0], use[1])


# ── an edge's paint ─────────────────────────────────────────────────────────
def edge_lines(e, cum):
    """Paint of an edge as pieces in arclength `cum`:
    ('line', a, b, offsets per station, width) and ('poly', [(s, r)])
    (r = metres right of the axis). Dashes are laid out over the whole run,
    so a pattern does not restart where the mesh is cut."""
    out = []
    n = len(e.p)
    secs = [mapping.section(int(k)) for k in e.sec]
    edge_on = np.array([s["edge"] for s in secs])
    LW = kit.LW

    def add(mask, off, dash=None, width=LW):
        for i, j in layout._runs(mask):
            a, b = float(cum[i]), float(cum[j])
            if b - a < 0.5:
                continue
            runs = kit.fit_dashes(a, b, *dash) if dash else [(a, b)]
            for ra, rb in runs:
                out.append(("line", ra, rb, off, width))

    solid_l = np.ones(n, dtype=bool)
    solid_r = np.ones(n, dtype=bool)
    for z in e.zones:
        lo, hi = sorted((z["s_tip"], z["s_end"]))
        m = (e.s > lo - 1e-6) & (e.s < hi + 1e-6)
        (solid_r if z["side"] > 0 else solid_l)[m] = False
    mw = int(e.rank.min()) <= 1
    if e.oneway:
        for mask, off in ((solid_l, e.bL), (solid_r, e.bR)):
            add(mask & edge_on, off)
            # beside an acceleration / deceleration lane: the wide dashed line
            open_ = ~mask
            open_[:-1] |= ~mask[1:]
            open_[1:] |= ~mask[:-1]
            add(open_, off, (kit.DASH_H, kit.GAP_H) if mw else (3.0, 3.0), kit.LW_WIDE)
        lw = float(np.median((e.bR - e.bL) / np.maximum(1, e.lanes)))
        dash = next((s["lane_dash"] for s in secs if s["lane_dash"]), None)
        if dash:
            for k in range(1, int(e.lanes.max())):
                add((e.bR - e.bL) > (k + 0.6) * lw, e.bL + k * lw, dash)
    else:
        add(edge_on & (e.lanes >= 2), e.bL)
        add(edge_on & (e.lanes >= 2), e.bR)
        mid = (e.bL + e.bR) / 2
        cdash = np.array([s["centre"] is not None for s in secs])
        cd = next((s["centre"] for s in secs if s["centre"]), (kit.DASH_C, kit.GAP_C))
        add(cdash & (e.lanes == 2), mid, cd)
        ld = next((s["lane_dash"] for s in secs if s["lane_dash"]), None)
        has_ld = np.array([s["lane_dash"] is not None for s in secs])
        for lanes in sorted({int(v) for v in e.lanes if v >= 3}):
            m = (e.lanes == lanes) & has_ld
            for k in range(1, lanes):
                off = e.bL + (e.bR - e.bL) * k / lanes
                if k * 2 == lanes:
                    add(m, off)                         # 2 + 2 and more: solid centre line
                elif ld:
                    add(m, off, ld)
    # attachment zones: the branch's outer line, the nose with its hatching
    for z in e.zones:
        sd = z["side"]
        lo, hi = sorted((z["s_nose"], z["s_end"]))
        m = (e.s > lo - 1e-6) & (e.s < hi + 1e-6)
        if m.sum() >= 2:
            # valid at every station: a thinned mesh interpolates between the ones it keeps
            off = sd * (z["offset"](e.s) + z["bo"])
            add(m, off)
        lo, hi = sorted((z["s_nose"], z["s_tip"]))
        m = (e.s > lo - 1e-6) & (e.s < hi + 1e-6)
        idx = np.nonzero(m)[0]
        if len(idx) >= 2:
            off = sd * (z["offset"](e.s) - z["bi"])
            o = off[idx]
            add(m, off)
            # hatching across the nose: bars at 45 degrees every 4 m, clear of both lines
            cs = cum[idx]
            if cs[-1] - cs[0] > 6.0 and np.all(np.diff(cs) > 1e-6):
                rb_ = sd * z["qb"]
                th, gap = 0.6, kit.EDGE_IN
                sgn = 1.0 if z["sig"] > 0 else -1.0
                x = cs[0] + 2.0
                while x < cs[-1] - 2.0:
                    w = abs(float(np.interp(x, cs, o)) - rb_) - 2 * gap
                    x2 = x + sgn * w
                    if w >= 0.7 and cs[0] < x2 < cs[-1] - th:
                        ro = float(np.interp(x2, cs, o))
                        d = 1.0 if ro > rb_ else -1.0
                        out.append(("poly", [(x, rb_ + d * gap), (x + th, rb_ + d * gap), (x2 + th, ro - d * gap), (x2, ro - d * gap)]))
                    x += 4.0
    return out


def _band(pl, s, lo, hi, a, b, mat, z=0.0):
    """Polygon between right-offsets lo and hi (per station of s) from a to b."""
    i0, i1 = int(np.searchsorted(s, a, "right")), int(np.searchsorted(s, b, "left"))
    ss = np.concatenate(([a], s[i0:i1], [b]))
    lo_v, hi_v = np.interp(ss, s, lo), np.interp(ss, s, hi)
    pl.poly([(x, -u) for x, u in zip(ss, lo_v)] + [(x, -u) for x, u in zip(ss[::-1], hi_v[::-1])], mat, z)


def _mouth(pl, s_port, sign, e, i, end, rule):
    """Markings where an edge meets a junction: zebra, stop line or give-way
    teeth on the lanes that arrive. sign = +1: inwards is +s."""
    eL, bL, bR, eR = float(e.eL[i]), float(e.bL[i]), float(e.bR[i]), float(e.eR[i])
    mid = (bL + bR) / 2

    def rect(d0, d1, r0, r1, mat):
        a, b = s_port + sign * d0, s_port + sign * d1
        pl.poly([(a, -r0), (b, -r0), (b, -r1), (a, -r1)], mat)

    if e.oneway:
        arr = (bL, bR) if end == 1 else None
    else:
        arr = (mid, bR) if end == 1 else (bL, mid)
    d = 0.3
    if rule.get("zebra"):
        rect(0.4, 0.6 + kit.ZEBRA_LEN, eL, eR, "Asphalt")
        w = eR - eL
        k = int((w - kit.ZEBRA_STRIPE - 0.3) / kit.ZEBRA_PITCH) + 1
        r = (eL + eR) / 2 - (k - 1) * kit.ZEBRA_PITCH / 2
        for _ in range(k):
            rect(0.5, 0.5 + kit.ZEBRA_LEN, r - kit.ZEBRA_STRIPE / 2, r + kit.ZEBRA_STRIPE / 2, kit.ZEBRA_MAT)
            r += kit.ZEBRA_PITCH
        d = 0.5 + kit.ZEBRA_LEN + 1.0
    if arr is None or not rule.get("line"):
        return
    r0, r1 = arr[0] + 0.12, arr[1] - 0.05
    if rule["line"] == "stop":
        rect(d, d + kit.STOP_W, r0, r1, "MarkWhite")
    else:
        base, pitch = 0.5, 0.75
        k = max(1, int((r1 - r0 + pitch - base) / pitch))
        r = (r0 + r1) / 2 - (k - 1) * pitch / 2
        sb, sa = s_port + sign * d, s_port + sign * (d + 0.6)
        for _ in range(k):
            pl.poly([(sb, -(r - base / 2)), (sb, -(r + base / 2)), (sa, -r)], "MarkWhite")
            r += pitch


def _chunks(e, cum, hide):
    """[(i0, i1, mode)]: station ranges drawn as one plan; mode 0 = on the
    ground, 1 = deck, 2 = tube, 3 = the floor of a chamber (a junction
    inside a tunnel builds the walls and the ceiling: emit_chamber)."""
    out = []
    n = len(e.p)
    cham = getattr(e, "cham", None)

    def mode(k):
        if e.tube[k] and e.tube[k + 1]:
            return 3 if cham is not None and cham[k] and cham[k + 1] else 2
        return 1 if (e.bridge[k] and e.bridge[k + 1]) else 0

    i = 0
    while i < n - 1:
        if cum[i + 1] - cum[i] < 1e-6 or (hide[i] and hide[i + 1]):
            i += 1
            continue
        md = mode(i)
        j = i
        while (j < n - 1 and j - i < CHUNK and cum[j + 1] - cum[j] >= 1e-6 and not (hide[j] and hide[j + 1])
               and mode(j) == md):
            j += 1
        out.append((i, j, md))
        i = j
    return out


def _thin(i0, i1, cum, cols, secs, tol=0.03):
    """Stations of a chunk that are needed: the others lie within `tol` of
    the straight line between their kept neighbours in every column
    (pavement corners, height, lines, room outside)."""
    keep = [i0]
    a = i0
    while a < i1:
        b = a + 1
        while b < i1:
            c = b + 1
            if secs[c - 1] != secs[a] or cum[c] - cum[a] > 60.0:
                break
            f = ((cum[a + 1:c] - cum[a]) / (cum[c] - cum[a]))[:, None]
            if np.abs(cols[a] + (cols[c] - cols[a]) * f - cols[a + 1:c]).max() > tol:
                break
            b = c
        keep.append(b)
        a = b
    return np.array(keep)


def emit_edge(T, net, e, pv, terrain=None):
    n = len(e.p)
    cum = np.concatenate(([0.0], np.cumsum(np.hypot(*np.diff(e.p, axis=0).T))))
    hide = tunnel_runs(e)
    e.hide = hide
    pieces = edge_lines(e, cum)
    NL = -e.nr
    cols = np.column_stack([e.p + e.nr * e.eL[:, None], e.p + e.nr * e.eR[:, None], e.z, e.bL, e.bR, e.use[0], e.use[1]])
    zebras = [float(np.interp(s, e.s, cum)) for s, kind in e.feat_s
              if kind == "crossing" and min(s - e.s[0], e.s[-1] - s) > mapping.ZEBRA_REACH_M]
    chunks = _chunks(e, cum, hide)
    hood = tube_hood(e, cum, terrain) if e.tube.any() else None
    for i0, i1, mode in chunks:
        deck, tube, lined = mode == 1, mode >= 2, mode == 2
        sl = _thin(i0, i1, cum, cols, e.sec)
        if tube:
            # where the tube shows, its lid follows the terrain: every station
            sl = np.array(sorted(set(sl.tolist()) | {k for k in range(i0, i1 + 1) if hood[k]}))
        s = cum[sl] - cum[i0]
        Lc = float(s[-1])
        eL, eR = e.eL[sl], e.eR[sl]
        xf, _len = kit.polyline_xf(e.p[sl], zs=[float(v) for v in e.z[sl]], normals=[(float(a), float(b)) for a, b in NL[sl]])
        pl = kit.Plan(xf=xf, skirt=kit.DECK_DEPTH if deck else 0.0, skirt_mat="Concrete", soffit="Concrete" if deck else None)
        wmax = float(max(-eL.min(), eR.max())) + 6.0
        pl.port((0.0, -wmax), (0.0, wmax))
        pl.port((Lc, -wmax), (Lc, wmax))
        m = len(s)
        rails = {-1.0: [], 1.0: []}
        for k in range(m - 1):
            a, b = float(s[k]), float(s[k + 1])
            rs = mapping.section(int(e.sec[sl[k]]))
            for sgn, edge, outs, use, rail in ((-1.0, eL, rs["out_l"], e.use[0][sl], rs["rail_l"]),
                                               (1.0, eR, rs["out_r"], e.use[1][sl], rs["rail_r"])):
                if deck and not rs["bridge"]:
                    outs = [(kit.PARAPET_KERB, "Concrete", 0.15), (kit.PARAPET_W, "Concrete", kit.PARAPET_H)]
                    rail = None
                ca = 0.0
                for w, mat, z in outs:
                    w0a, w1a = min(ca, use[k]), min(ca + w, use[k])
                    w0b, w1b = min(ca, use[k + 1]), min(ca + w, use[k + 1])
                    pl.poly([(a, -(edge[k] + sgn * w0a)), (b, -(edge[k + 1] + sgn * w0b)),
                             (b, -(edge[k + 1] + sgn * w1b)), (a, -(edge[k] + sgn * w1a))], mat, z)
                    ca += w
                ok = rail is not None and not deck and use[k] >= ca - 1e-3 and use[k + 1] >= ca - 1e-3
                rails[sgn].append((ok, rail))
            pl.poly([(a, -eL[k]), (b, -eL[k + 1]), (b, -eR[k + 1]), (a, -eR[k])], "Asphalt")
        c0, c1 = float(cum[i0]), float(cum[i1])
        for pc in pieces:
            if pc[0] == "line":
                _t, a, b, off, w = pc
                a, b = max(a, c0), min(b, c1)
                if b - a > 0.02:
                    o = off[sl]
                    _band(pl, s, o - w / 2, o + w / 2, a - c0, b - c0, "MarkWhite")
            else:
                pts = pc[1]
                if all(c0 <= q[0] <= c1 for q in pts):
                    pl.poly([(q[0] - c0, -q[1]) for q in pts], "MarkWhite")
        for zc in zebras:
            if c0 + 2.5 <= zc <= c1 - 2.5 or (c0 <= zc <= c1 and Lc < 5.0):
                k = min(max(int(np.searchsorted(cum, zc)), i0), i1)
                _mouth(pl, zc - c0 - 0.5 - kit.ZEBRA_LEN / 2, 1.0, e, k, 0, {"zebra": True})
        if Lc > 7.5:
            if i0 == 0 and e.mouth[0]:
                _mouth(pl, 0.0, 1.0, e, 0, 0, e.mouth[0])
            if i1 == n - 1 and e.mouth[1]:
                _mouth(pl, Lc, -1.0, e, n - 1, 1, e.mouth[1])
        sink = TileSink(T, way=int(e.way[i0]), remap=TUBE_MATS if tube else None)
        pl.build(sink)
        if lined:
            wl = np.minimum(kit.TUN_WALK, e.use[0][sl])
            wr = np.minimum(kit.TUN_WALK, e.use[1][sl])
            shell = [bool(hood[sl[k]] and hood[sl[k + 1]]) for k in range(m - 1)]

            # distance to the tube's nearer end: the first metres behind a
            # portal are concrete, the rest of a tube that shows is earth
            run = next((a, b) for a, b in layout._runs(e.tube.astype(bool)) if a <= i0 and i1 <= b)
            c0 = float(cum[i0])

            def roof(sv, _u, p, c0=c0, run=run):
                t = terrain.sample(p[0], p[1], True) if terrain is not None else float("nan")
                if t == t and t - 0.3 > p[2]:
                    return t - 0.3, "Bank"
                d = min(c0 + sv - cum[run[0]], cum[run[1]] - c0 - sv)
                return p[2], ("Concrete" if d < HOOD_LIP_M else "Bank")

            # the earth bank beside a tube that shows ends short of other pavements (another tube)
            wpos = {}
            for k in range(m):
                for sgn, off in ((1.0, eL[k] - wl[k] - kit.TUN_SHELL), (-1.0, eR[k] + wr[k] + kit.TUN_SHELL)):
                    q = e.p[sl[k]] + e.nr[sl[k]] * off
                    wpos[(k, sgn)] = (float(q[0]), float(q[1]), float(e.z[sl[k]]) + 12.0)
            wroom = pv.room(wpos, ("E", e.id), TUBE_BANK_M, gap=1.6, below=24.0)

            def bank_out(k, sgn):
                return TUBE_BANK_M if k is None else wroom.get((k, sgn), TUBE_BANK_M)

            kit.tunnel_tube(sink, xf, [float(v) for v in s], [float(-(eL[k] - wl[k])) for k in range(m)],
                            [float(-(eR[k] + wr[k])) for k in range(m)], shell=shell, roof=roof,
                            bank=(bank_out, 5.0, "Bank"))
        elif not deck and not tube:
            emit_banks(sink, pl, xf, pv=pv, own=("E", e.id))
            for sgn, edge in ((-1.0, eL), (1.0, eR)):
                run = []
                for k in range(m):
                    ok = (k < m - 1 and rails[sgn][k][0]) or (k > 0 and rails[sgn][k - 1][0])
                    if ok:
                        r = rails[sgn][min(k, m - 2)][1] or rails[sgn][max(k - 1, 0)][1]
                        run.append(xf(float(s[k]), -(float(edge[k]) + sgn * r), 0.0))
                    if (not ok or k == m - 1) and run:
                        if len(run) >= 2:
                            kit.guardrail(sink, run, post_every=12.0, post_segs=4)
                        run = []
        sink.flush()
    emit_structures(T, e, cum, hide, pv)
    if hood is not None:
        emit_portals(T, net, e, cum, hood)


def _tube_walls(e, k):
    """(left, right) wall of the tube at station k, metres right of the axis."""
    return (float(e.eL[k] - min(kit.TUN_WALK, e.use[0][k])), float(e.eR[k] + min(kit.TUN_WALK, e.use[1][k])))


def tube_hood(e, cum, terrain):
    """Mask of tube stations where the tube lies in the terrain surface:
    there its outside is drawn (shell, a green lid up to the ground) and
    the terrain is cut out (terrain_holes.json, S3DTileManager)."""
    n = len(e.p)
    hood = np.zeros(n, dtype=bool)
    shallow = np.zeros(n, dtype=bool)
    for k in range(n):
        if not e.tube[k]:
            continue
        l, r = _tube_walls(e, k)
        top = float(e.z[k]) + kit.TUN_WALL_H + kit.tunnel_rise(-l, -r) + kit.TUN_SHELL
        t = float("inf")
        if terrain is not None:
            for off in (l - 1.0, (l + r) / 2, r + 1.0):
                q = e.p[k] + e.nr[k] * off
                h = terrain.sample(float(q[0]), float(q[1]), True)
                if h == h:
                    t = min(t, h)
        else:
            t = float(getattr(e, "ground", e.z)[k])
        shallow[k] = t < top + HOOD_COVER_M
    for i, j in layout._runs(e.tube.astype(bool)):
        sh = shallow[i:j + 1].copy()
        c = cum[i:j + 1]
        sh |= (c - c[0] < HOOD_PORTAL_M) | (c[-1] - c < HOOD_PORTAL_M)
        idx = np.flatnonzero(sh)
        if len(idx):
            # widen along the tube by HOOD_REACH_M
            lo = np.searchsorted(c[idx], c - HOOD_REACH_M, side="left")
            hi = np.searchsorted(c[idx], c + HOOD_REACH_M, side="right")
            sh = hi > lo
        hood[i:j + 1] = sh
    return hood


def _dp(pts, tol):
    """Douglas-Peucker on 2D points: indices kept."""
    keep = [0, len(pts) - 1]
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        d = pts[b] - pts[a]
        l = math.hypot(*d) or 1.0
        dist = np.abs((pts[a + 1:b, 0] - pts[a, 0]) * d[1] - (pts[a + 1:b, 1] - pts[a, 1]) * d[0]) / l
        k = int(np.argmax(dist))
        if dist[k] > tol:
            keep.append(a + 1 + k)
            stack += [(a, a + 1 + k), (a + 1 + k, b)]
    return sorted(keep)


def emit_portals(T, net, e, cum, hood):
    """Portal walls at the ends of every tube of the edge and the terrain
    cut-outs over its hooded stretches."""
    n = len(e.p)
    NL = -e.nr
    xf, _len = kit.polyline_xf(e.p, zs=[float(v) for v in e.z], normals=[(float(a), float(b)) for a, b in NL])
    sink = TileSink(T, way=0)

    def continues(end):
        """The tube goes on in another edge at this end (no portal)."""
        node = e.node[end]
        if node is None:
            return True                     # the edge ends with the box
        legs = (net.junctions if node[0] == "J" else net.roundabouts).get(node[1], {}).get("legs", ())
        for eid, en in legs:
            o = net.edges.get(eid)
            if o is not None and o is not e and not o.dead and hasattr(o, "tube") and o.tube[0 if en == 0 else -1]:
                return True
        return False

    for i, j in layout._runs(e.tube.astype(bool)):
        for k, facing, end in ((i, -1, 0), (j, 1, 1)):
            if (k == 0 and continues(0)) or (k == n - 1 and continues(1)):
                continue
            l, r = _tube_walls(e, k)
            kit.tunnel_portal(sink, xf, float(cum[k]), -l, -r, facing)
        for a, b in layout._runs(hood[i:j + 1]):
            a, b = a + i, b + i
            mid = np.array([e.p[k] + e.nr[k] * sum(_tube_walls(e, k)) / 2 for k in range(a, b + 1)])
            half = max((_tube_walls(e, k)[1] - _tube_walls(e, k)[0]) / 2 for k in range(a, b + 1)) + kit.TUN_SHELL + 0.2
            ks = _dp(mid, 0.3)
            for u, v in zip(ks, ks[1:]):
                p, q = mid[u], mid[v]
                d = (q - p) / max(1e-6, math.hypot(*(q - p)))
                # joints overlap; the cut ends flush with the portal's back and with the hood
                # joints overlap by enough for a bend of 25 degrees between two rectangles
                lap = half * 0.25 + 0.3
                p2 = p - d * (lap if u != ks[0] else (-kit.TUN_PORTAL_T * 0.5 if a == i else 0.0))
                q2 = q + d * (lap if v != ks[-1] else (-kit.TUN_PORTAL_T * 0.5 if b == j else 0.0))
                T.holes.append([round(float(p2[0]), 2), round(float(p2[1]), 2), round(float(q2[0]), 2), round(float(q2[1]), 2),
                                round(float(half), 2)])
    # Under a terrain tile's edge the tile's skirt hangs into the tube (20 m
    # and more below the ground): cut the skirts there (negative half width).
    tl = float(TILE)
    walls = np.array([_tube_walls(e, k) for k in range(n)])
    mid_all = e.p + e.nr * walls.mean(axis=1)[:, None]
    half_all = (walls[:, 1] - walls[:, 0]) / 2 + kit.TUN_SHELL + 1.0
    to_line = np.minimum(np.abs(mid_all[:, 0] - np.round(mid_all[:, 0] / tl) * tl), np.abs(mid_all[:, 1] - np.round(mid_all[:, 1] / tl) * tl))
    near = e.tube.astype(bool) & (to_line < half_all + 3.0)
    near[1:] |= near[:-1].copy() & e.tube[1:].astype(bool)          # one station more at both ends
    near[:-1] |= near[1:].copy() & e.tube[:-1].astype(bool)
    for a, b in layout._runs(near):
        ks = [a + k for k in _dp(mid_all[a:b + 1], 0.3)]
        half = float(half_all[a:b + 1].max())
        for u, v in zip(ks, ks[1:]):
            p, q = mid_all[u], mid_all[v]
            d = (q - p) / max(1e-6, math.hypot(*(q - p)))
            p2, q2 = p - d * (half * 0.25 + 0.3), q + d * (half * 0.25 + 0.3)
            T.holes.append([round(float(p2[0]), 2), round(float(p2[1]), 2), round(float(q2[0]), 2), round(float(q2[1]), 2),
                            -round(half, 2)])
    sink.flush()


def emit_structures(T, e, cum, hide, pv):
    """Abutment walls at both ends of a deck, wall piers under a long one
    (none where a road passes below)."""
    if not e.bridge.any():
        return
    sink = TileSink(T, way=0)
    ground = getattr(e, "ground", e.z)

    def wall(i, s_at, half_len, inset, z_top, z_bot):
        k = min(max(int(np.searchsorted(cum, s_at)), 1), len(cum) - 1)
        f = (s_at - cum[k - 1]) / max(1e-6, cum[k] - cum[k - 1])
        p = e.p[k - 1] + (e.p[k] - e.p[k - 1]) * f
        nr = e.nr[k - 1] + (e.nr[k] - e.nr[k - 1]) * f
        nr = nr / max(1e-9, math.hypot(*nr))
        t = np.array([-nr[1], nr[0]])
        l, r = float(e.eL[i]) + inset, float(e.eR[i]) - inset
        pts = [p + nr * l - t * half_len, p + nr * r - t * half_len, p + nr * r + t * half_len, p + nr * l + t * half_len]
        return [(float(q[0]), float(q[1])) for q in pts], z_top, z_bot

    for i, j in layout._runs(e.bridge.astype(bool) & ~hide):
        L = cum[j] - cum[i]
        if L < 4.0:
            continue
        for k, s_at in ((i, cum[i] + 0.45), (j, cum[j] - 0.45)):
            pts, zt, zb = wall(k, s_at, 0.4, -0.75, float(e.z[k]) - 0.04, min(float(ground[k]) - 1.5, float(e.z[k]) - 2.5))
            sink.prism(pts, zb, zt, "ConcreteDark", top=False)
        if L > 1.5 * PIER_EVERY_M:
            cnt = int(round(L / PIER_EVERY_M))
            for q in range(1, cnt):
                s_at = cum[i] + L * q / cnt
                zd = float(np.interp(s_at, cum, e.z))
                g = float(np.interp(s_at, cum, ground))
                if zd - kit.DECK_DEPTH - g < 2.0:
                    continue
                k = min(max(int(np.searchsorted(cum, s_at)), i), j)
                pts, zt, zb = wall(k, s_at, 0.4, 1.0, zd - kit.DECK_DEPTH + 0.03, g - 1.5)
                foot = Polygon(pts).buffer(1.5)
                if pv.tree is not None and any(pv.owner[m] != ("E", e.id) and pv.zs[m] < zd - 3.0
                                               for m in pv.tree.query(foot, predicate="intersects")):
                    continue
                sink.prism(pts, zb, zt, "ConcreteDark", top=False)
    sink.flush()


# ── junctions and roundabouts ───────────────────────────────────────────────
def _legs(net, legs):
    out = []
    for eid, end in legs:
        e = net.edges.get(eid)
        if e is None or e.dead or not hasattr(e, "z"):
            continue
        left, right, d, ax = layout.port_corners(e, end)
        i = 0 if end == 0 else -1
        rs = mapping.section(int(e.sec[i]))
        # the section's outside, left / right seen looking out of the node
        outs = (rs["out_l"], rs["out_r"]) if end == 0 else (rs["out_r"], rs["out_l"])
        sw = [any(m == "Sidewalk" for _w, m, _z in o) for o in outs]
        out.append({"e": e, "end": end, "left": left, "right": right, "d": d, "rs": rs, "sidewalk": sw,
                    "kerb": rs["kerb"], "edge": rs["edge"] and int(e.lanes[i]) >= 2 or (rs["edge"] and e.oneway)})
    return out


def _local(g, c):
    return shapely.affinity.translate(g, -c[0], -c[1])


def _polys(g):
    if g is None or g.is_empty:
        return []
    return [p for p in getattr(g, "geoms", [g]) if p.geom_type == "Polygon" and p.area > 0.02]


def _paint(pl, g, mat, z=0.0):
    for p in _polys(g):
        pl.poly(list(p.exterior.coords)[:-1], mat, z)


def _port_cut(lg, c, reach=30.0, back=0.0):
    """Everything beyond a leg's port (the leg's own ground)."""
    l, r, d = lg["left"] - c, lg["right"] - c, lg["d"]
    w = l - r
    w = w / max(1e-9, math.hypot(*w))
    return Polygon([l + w * reach - d * back, r - w * reach - d * back, r - w * reach + d * reach, l + w * reach + d * reach])


def _mouth_cut(lg, c, depth=0.7):
    """The strip just inside a port between the leg's edge lines (the whole
    port when the leg has none): an edge line does not cross a mouth."""
    l, r, d = lg["left"] - c, lg["right"] - c, lg["d"]
    w = l - r
    width = math.hypot(*w)
    w = w / max(1e-9, width)
    ins = (kit.EDGE_IN + kit.LW / 2) if lg["edge"] else -1.0
    a, b = l - w * ins, r + w * ins
    return Polygon([a + d * 0.05, b + d * 0.05, b - d * depth, a - d * depth])


def _outside(pl, P, legs, c, pv, own, z):
    """Verge or kerb and sidewalk around a pavement polygon P (local
    coordinates), corner by corner between the legs."""
    cuts = unary_union([_port_cut(lg, c) for lg in legs]) if legs else None
    wmax = kit.URB_SW
    ring = P.buffer(wmax, quad_segs=4).difference(P)
    if cuts is not None:
        ring = ring.difference(cuts)
    world = shapely.affinity.translate(P, c[0], c[1])
    for other in pv.near(world, own, z, reach=wmax + 0.5):
        o = _local(other, c)
        ring = ring.difference(o.buffer(max(0.02, P.distance(o) / 2), quad_segs=2))
    kerb_band = P.buffer(kit.URB_KERB, quad_segs=4)
    verge = P.buffer(min(mapping.VERGE_M, wmax), quad_segs=4)
    for piece in _polys(ring):
        la = next((lg for lg in legs if piece.distance(Point(*(lg["left"] - c))) < 0.08), None)
        lb = next((lg for lg in legs if piece.distance(Point(*(lg["right"] - c))) < 0.08), None)
        adj = [(lg, k) for lg, k in ((la, 0), (lb, 1)) if lg is not None]
        if adj and all(lg["kerb"] for lg, _k in adj):
            if all(lg["sidewalk"][k] for lg, k in adj):
                _paint(pl, piece, "Sidewalk", kit.URB_SH)
            else:
                _paint(pl, piece.intersection(P.buffer(kit.URB_KERB + 0.5, quad_segs=4)), "Grass", kit.URB_SH)
            _paint(pl, piece.intersection(kerb_band), "Kerb", kit.URB_SH)
        else:
            _paint(pl, piece.intersection(verge), "Grass", 0.0)


def _edge_band(pl, P, legs, c):
    """Edge line along the pavement outline, open at the mouths."""
    if not legs or sum(1 for lg in legs if lg["edge"]) * 2 < len(legs):
        return
    band = P.buffer(-(kit.EDGE_IN - kit.LW / 2)).difference(P.buffer(-(kit.EDGE_IN + kit.LW / 2)))
    band = band.difference(unary_union([_mouth_cut(lg, c) for lg in legs]))
    _paint(pl, band, "MarkWhite")


def _ports(pl, legs, c):
    for lg in legs:
        l, r = lg["left"] - c, lg["right"] - c
        w = l - r
        w = w / max(1e-9, math.hypot(*w))
        pl.port(tuple(l + w * 8.0), tuple(r - w * 8.0))


CHAMBER_HEAD_M = 0.4       # the chamber's ceiling over the crown of its widest tube
CHAMBER_MAX_M = 250.0      # a leg belongs to the chamber at most this far
CHAMBER_PILLAR_M = 0.5     # two tubes are apart when this much rock lies between their shells


def _leg_range(e, end, m):
    """Station indices of the leg's first m intervals, from the node outwards."""
    return list(range(0, m + 1)) if end == 0 else list(range(len(e.p) - 1, len(e.p) - 2 - m, -1))


def plan_chambers(net):
    """Junctions inside a tunnel: how far the chamber reaches along every
    leg. A slip road joins a tube at a few degrees, so the two tubes run
    into each other for tens of metres before the junction: there neither
    has a lining of its own (e.cham), the chamber is built around both."""
    for e in net.edges.values():
        if not e.dead and hasattr(e, "tube"):
            e.cham = np.zeros(len(e.p), dtype=bool)
    grow = kit.TUN_WALK + kit.TUN_SHELL + CHAMBER_PILLAR_M / 2.0
    for j in net.junctions.values():
        if not j.get("tube") or "z" not in j:
            continue
        legs = [(net.edges[i], end) for i, end in j["legs"] if i in net.edges and not net.edges[i].dead and hasattr(net.edges[i], "z")]
        quads = []
        for e, end in legs:
            n = len(e.p)
            cum = np.concatenate(([0.0], np.cumsum(np.hypot(*np.diff(e.p, axis=0).T))))
            L, R = layout.edge_xy(e, e.eL - grow), layout.edge_xy(e, e.eR + grow)
            qs = []
            for m in range(n - 1):
                a, b = (m, m + 1) if end == 0 else (n - 1 - m, n - 2 - m)
                if not (e.tube[a] and e.tube[b]) or abs(cum[b] - cum[n - 1 if end else 0]) > CHAMBER_MAX_M:
                    break
                g = Polygon([L[a], L[b], R[b], R[a]])
                qs.append((g if g.is_valid else g.buffer(0), b))
            quads.append(qs)
        ext = []
        for k, (e, end) in enumerate(legs):
            others = unary_union([g for o, qs in enumerate(quads) if o != k for g, _b in qs]) if len(quads) > 1 else None
            m = 0
            for g, b in quads[k]:
                free = others is None or others.is_empty or not g.intersects(others)
                if free and e.use[0][b] >= kit.TUN_WALK - 0.01 and e.use[1][b] >= kit.TUN_WALK - 0.01:
                    break
                m += 1
            m = min(m, max(0, len(quads[k]) - 1))        # the tube goes on behind the chamber
            ext.append(m)
            if m:
                e.cham[_leg_range(e, end, m)] = True
        j["cham"] = [(e.id, end, m) for (e, end), m in zip(legs, ext)]


def emit_chamber(T, net, j, P, legs, c, zj, xf, terrain=None):
    """A junction inside a tunnel (a motorway exit in the tube): a chamber
    over the junction's pavement P (local coordinates) and over the legs as
    far as their tubes run into each other (plan_chambers). The walls stand
    TUN_WALK outside the pavements, where the tubes' walls arrive, with the
    walkway between; the ceiling lies over the crown of the widest tube and
    follows the road's height, with a wall over the vault of every tube
    that opens into the chamber and the tubes' lamp bands running on under
    it. Where little ground lies over the chamber its outside shows like a
    tube's: a lid up to the terrain, and the terrain is cut out over it."""
    ports, strips = [], []
    for eid, end, m in j.get("cham", ()):
        e = net.edges[eid]
        idx = _leg_range(e, end, m)
        k = idx[-1]
        l, r = _tube_walls(e, k)
        t = np.array([-e.nr[k][1], e.nr[k][0]]) * (1.0 if end == 0 else -1.0)      # out of the chamber
        if m:
            strips.append(Polygon(np.vstack([e.p[idx] + e.nr[idx] * e.eL[idx][:, None], (e.p[idx] + e.nr[idx] * e.eR[idx][:, None])[::-1]]) - c))
        k0 = idx[0]
        l0, r0 = _tube_walls(e, k0)
        ports.append({"m": e.p[k] + e.nr[k] * (l + r) / 2.0 - c, "w": e.nr[k], "d": t, "half": (r - l) / 2.0, "z": float(e.z[k]),
                      "rise": kit.tunnel_rise((r - l) / 2.0, -(r - l) / 2.0), "pts": e.p[idx] - c, "zs": e.z[idx].astype(float),
                      "lamp": [e.p[idx] + e.nr[idx] * ((l + r) / 2.0 + sg * (r - l) / 2.0 * math.cos(math.radians(62.0))) - c
                               for sg in (1.0, -1.0)],
                      "m0": e.p[k0] + e.nr[k0] * (l0 + r0) / 2.0 - c, "d0": np.array([-e.nr[k0][1], e.nr[k0][0]]) * (1.0 if end == 0 else -1.0)})
    if not ports:
        return
    floor = unary_union([P] + [g if g.is_valid else g.buffer(0) for g in strips])
    cuts = unary_union([Polygon([pt["m"] + pt["w"] * (pt["half"] + 2.5) + pt["d"] * 0.0, pt["m"] - pt["w"] * (pt["half"] + 2.5),
                                 pt["m"] - pt["w"] * (pt["half"] + 2.5) + pt["d"] * 4.0, pt["m"] + pt["w"] * (pt["half"] + 2.5) + pt["d"] * 4.0])
                        for pt in ports])
    C = floor.buffer(kit.TUN_WALK, join_style=2, mitre_limit=2.0).difference(cuts)
    C = max(_polys(C), key=lambda g: g.area, default=None)
    if C is None:
        return
    C = shapely.geometry.polygon.orient(Polygon(C.exterior), 1.0)       # counter-clockwise: the inside lies left
    H = kit.TUN_WALL_H + max(pt["rise"] for pt in ports) + CHAMBER_HEAD_M
    centre = np.array(P.representative_point().coords[0])

    def zfloor(x, y):
        """The road's height under a point of the chamber: that of the nearest leg."""
        best, bz = 1e18, zj
        q = np.array([x, y])
        for pt in ports:
            pts, zs = pt["pts"], pt["zs"]
            if len(pts) < 2:
                d, z = float(np.hypot(*(q - pts[0]))), float(zs[0])
            else:
                cum = np.concatenate(([0.0], np.cumsum(np.hypot(*np.diff(pts, axis=0).T))))
                sv, _off, d = layout.geom.project(pts, cum, q)
                z = float(np.interp(sv, cum, zs))
            if d < best:
                best, bz = d, z
        return bz

    at3 = lambda x, y, v: (float(x + c[0]), float(y + c[1]), zfloor(x, y) + v)      # noqa: E731

    def on_port(a, b):
        for pt in ports:
            if all(abs(float(np.dot(q - pt["m"], pt["d"]))) < 0.06 and abs(float(np.dot(q - pt["m"], pt["w"]))) < pt["half"] + 0.3 for q in (a, b)):
                return True
        return False

    # the junction's own floor (the legs draw theirs)
    pl = kit.Plan(xf=xf, skirt=0.0)
    _paint(pl, P, "Asphalt")
    _edge_band(pl, P, legs, c)
    _ports(pl, legs, c)
    sink = TileSink(T, remap=TUBE_MATS)
    pl.build(sink)

    # how much ground lies over the chamber
    ring = np.array(C.exterior.coords)[:-1]

    def ground(x, y):
        t = terrain.sample(float(x + c[0]), float(y + c[1]), True) if terrain is not None else float("nan")
        return t if t == t else float("inf")

    shows = any(ground(x, y) < zfloor(x, y) + H + kit.TUN_SHELL + HOOD_COVER_M for x, y in list(ring) + [tuple(centre)])

    def lid_z(x, y):
        top, t = zfloor(x, y) + H + kit.TUN_SHELL, ground(x, y)
        return max(top, t - 0.3) if t < float("inf") else top

    def flat(g, v, mat, down):
        """g at v over the floor (None: the lid), seen from below or from above."""
        for piece in _polys(g):
            for tri in shapely.constrained_delaunay_triangles(piece).geoms:
                xy = list(tri.exterior.coords)[:3]
                q = [at3(x, y, v) if v is not None else (float(x + c[0]), float(y + c[1]), lid_z(x, y)) for x, y in xy]
                kit._face_to(sink, q, mat, (q[0][0], q[0][1], q[0][2] + (50.0 if down else -50.0)), toward=False)

    # the walkway around the pavements, its kerb face
    walk = C.difference(floor.buffer(0.01))
    flat(walk, kit.TUN_WALK_H, "TunnelWalk", False)
    edge = C.exterior
    for piece in _polys(walk):
        rp = np.array(piece.exterior.coords)
        for a, b in zip(rp[:-1], rp[1:]):
            mid = (a + b) / 2.0
            if float(np.hypot(*(b - a))) < 1e-3 or edge.distance(Point(*mid)) < 0.05:
                continue
            nrm = np.array([-(b - a)[1], (b - a)[0]]) / float(np.hypot(*(b - a)))
            out = mid + nrm * 0.3 if not piece.contains(Point(*(mid + nrm * 0.05))) else mid - nrm * 0.3
            kit._face_to(sink, [at3(a[0], a[1], 0.0), at3(b[0], b[1], 0.0), at3(b[0], b[1], kit.TUN_WALK_H), at3(a[0], a[1], kit.TUN_WALK_H)],
                         "TunnelWalk", at3(out[0], out[1], 0.1))

    # the walls, the wall over every tube's vault
    n = len(ring)
    perim = 0.0
    for k in range(n):
        a, b = ring[k], ring[(k + 1) % n]
        seg = float(np.hypot(*(b - a)))
        if seg < 1e-4:
            continue
        if not on_port(a, b):
            inside = (a + b) / 2.0 + np.array([-(b - a)[1], (b - a)[0]]) / seg
            tgt = at3(inside[0], inside[1], 1.5)
            for z0, z1, mat in ((0.0, kit.TUN_WALL_H, "TunnelWall"), (kit.TUN_WALL_H, H, "TunnelVault")):
                kit._face_to(sink, [at3(a[0], a[1], z0), at3(b[0], b[1], z0), at3(b[0], b[1], z1), at3(a[0], a[1], z1)], mat, tgt,
                             uvs=[(perim, z0), (perim + seg, z0), (perim + seg, z1), (perim, z1)])
        perim += seg
    # the outside of a chamber that shows: its shell TUN_SHELL outside the walls, open where a tube leaves
    O = shapely.geometry.polygon.orient(Polygon(C.buffer(kit.TUN_SHELL, join_style=2, mitre_limit=2.0).exterior), 1.0)
    if shows:
        oring = np.array(O.exterior.coords)[:-1]
        mouths = [shapely.LineString([pt["m"] + pt["w"] * (pt["half"] + kit.TUN_SHELL), pt["m"] - pt["w"] * (pt["half"] + kit.TUN_SHELL)]) for pt in ports]
        for k in range(len(oring)):
            a, b = oring[k], oring[(k + 1) % len(oring)]
            seg = float(np.hypot(*(b - a)))
            if seg < 1e-4 or any(mo.distance(Point(*((a + b) / 2.0))) < kit.TUN_SHELL + 0.25 for mo in mouths):
                continue
            inside = (a + b) / 2.0 + np.array([-(b - a)[1], (b - a)[0]]) / seg
            A, B = at3(a[0], a[1], -1.0), at3(b[0], b[1], -1.0)
            kit._face_to(sink, [A, B, (B[0], B[1], lid_z(*b)), (A[0], A[1], lid_z(*a))], "Concrete", at3(inside[0], inside[1], 1.5), toward=False)
    for pt in ports:
        prof, _m = kit.tunnel_profile(pt["half"], -pt["half"])
        arch = prof[1:-1]
        back = pt["m"] - pt["d"] * 2.0
        tgt = (float(back[0] + c[0]), float(back[1] + c[1]), pt["z"] + 1.5)
        at = lambda u, v, pt=pt: (float(pt["m"][0] + pt["w"][0] * u + c[0]), float(pt["m"][1] + pt["w"][1] * u + c[1]), pt["z"] + v)      # noqa: E731
        for (u0, v0), (u1, v1) in zip(arch, arch[1:]):
            kit._face_to(sink, [at(u0, v0), at(u1, v1), at(u1, H), at(u0, H)], "TunnelVault", tgt)

    # the ceiling, the lamp bands of the tubes under it, the lid outside
    flat(C, H, "TunnelVault", True)
    inner = C.buffer(-0.3)
    for pt in ports:
        reach = max(0.0, float(np.dot(centre - pt["m0"], -pt["d0"]))) * 0.8
        for line in pt["lamp"]:
            pts = [tuple(q) for q in line[::-1]]
            if reach > 1.0:
                pts.append(tuple(line[0] - pt["d0"] * reach))
            if len(pts) >= 2:
                flat(shapely.LineString(pts).buffer(kit.TUN_LAMP_W / 2.0, cap_style=2, join_style=2).intersection(inner), H - 0.04, "TunnelLamp", True)
    if shows:
        flat(O, None, "Bank", False)
    sink.flush()

    # terrain over the junction itself (the legs cut theirs as tubes): cut out where the chamber
    # shows; under a tile's edge the tile's skirt is cut
    tl = float(TILE)
    for pt in ports:
        p = pt["m0"] + c + pt["d0"] * 0.5
        q = centre + c
        if math.hypot(*(q - p)) < 0.5:
            continue
        dq = (q - p) / math.hypot(*(q - p))
        q = q + dq * (pt["half"] * 0.5)
        half = pt["half"] + kit.TUN_SHELL + 0.2
        if shows:
            T.holes.append([round(float(p[0]), 2), round(float(p[1]), 2), round(float(q[0]), 2), round(float(q[1]), 2), round(half, 2)])
        mid = (p + q) / 2.0
        reach = half + math.hypot(*(q - p)) / 2.0 + 3.0
        if min(abs(mid[0] - round(mid[0] / tl) * tl), abs(mid[1] - round(mid[1] / tl) * tl)) < reach:
            T.holes.append([round(float(p[0]), 2), round(float(p[1]), 2), round(float(q[0]), 2), round(float(q[1]), 2), -round(half + 0.8, 2)])


def emit_junction(T, net, jid, j, pv, terrain=None):
    if "z" not in j or j.get("poly") is None or len(j["poly"]) < 3:
        return
    c = np.array(j["c"], dtype=float)
    P = Polygon(np.asarray(j["poly"]) - c)
    if not P.is_valid:
        P = P.buffer(0)
    P = max(_polys(P), key=lambda g: g.area, default=None)
    if P is None:
        return
    legs = _legs(net, j["legs"])
    zj = j["z"]
    xf = lambda x, y, z: (x + c[0], y + c[1], z + zj)      # noqa: E731
    if j.get("tube") and legs:
        emit_chamber(T, net, j, P, legs, c, zj, xf, terrain)
        return
    pl = kit.Plan(xf=xf, skirt=0.0)
    _outside(pl, P, legs, c, pv, ("J", jid), zj)
    _paint(pl, P, "Asphalt")
    _edge_band(pl, P, legs, c)
    _ports(pl, legs, c)
    sink = TileSink(T)
    pl.build(sink)
    emit_banks(sink, pl, xf, pv=pv, own=("J", jid))
    sink.flush()


def emit_roundabout(T, net, rid, rb, pv):
    """Kit roundabout on the fitted circle: verge, ring and flares, edge
    lines, give-way teeth on every entry, splitter islands on two-way legs,
    apron, kerb and grass island."""
    if "z" not in rb or rb.get("pave") is None or rb["pave"].is_empty:
        return
    c = np.array(rb["c"], dtype=float)
    zr = rb["z"]
    r_in, r_out = rb["r_in"], rb["r_out"]
    outer = max((Polygon(g.exterior) for g in _polys(rb["pave"])), key=lambda g: g.area)
    P = _local(outer, c)
    if not P.is_valid:
        P = max(_polys(P.buffer(0)), key=lambda g: g.area)
    legs = _legs(net, rb["legs"])
    xf = lambda x, y, z: (x + c[0], y + c[1], z + zr)      # noqa: E731
    pl = kit.Plan(xf=xf, skirt=0.0)
    _outside(pl, P, legs, c, pv, ("R", rid), zr)
    _paint(pl, P, "Asphalt")
    # outer edge line along the outline (flares, ring between the legs)
    band = P.buffer(-(kit.EDGE_IN - kit.LW / 2)).difference(P.buffer(-(kit.EDGE_IN + kit.LW / 2)))
    if legs:
        band = band.difference(unary_union([_mouth_cut(lg, c) for lg in legs]))
    _paint(pl, band, "MarkWhite")
    n_ring = 4 * int(math.ceil(kit.arc_n(r_out, 360.0) / 4.0))
    e_in = r_in + kit.EDGE_IN
    pl.arc((0, 0), e_in - kit.LW / 2, e_in + kit.LW / 2, 0.0, 360.0, "MarkWhite", 0.0, n_ring)
    if r_out - r_in >= 10.0:                      # two-lane ring: dashed lane line
        rm = (r_in + r_out) / 2
        k = max(4, int(round(2 * math.pi * rm / 12.0)))
        for i in range(k):
            a0 = 360.0 * (i + 0.25) / k
            pl.arc((0, 0), rm - kit.LW / 2, rm + kit.LW / 2, a0, a0 + 180.0 / k, "MarkWhite")
    inner = P.buffer(-(kit.EDGE_IN + 0.12))
    r0 = r_out - kit.EDGE_IN - kit.LW / 2
    r1 = r0 + 0.6
    for lg in legs:
        e, end = lg["e"], lg["end"]
        l, r, d = lg["left"] - c, lg["right"] - c, lg["d"]
        two_way = not e.oneway
        arrives = two_way or end == 1
        width = math.hypot(*(l - r))
        # where the lane divider (two-way: the middle; one-way: the right edge) meets the ring
        q = (l + r) / 2 if two_way else r
        b_ = float(q @ d)
        disc = b_ * b_ - (float(q @ q) - r_out * r_out)
        if disc <= 0.0:
            continue
        t_hit = b_ - math.sqrt(disc)               # distance from the port back to the ring
        if t_hit < 0.0:
            t_hit = b_ + math.sqrt(disc)
        hit = q - d * t_hit
        th0 = math.atan2(hit[1], hit[0])
        isl_b = 0.0
        if two_way and width >= 6.0 and t_hit > 4.5:
            isl_b = 0.8
            w = np.array([-d[1], d[0]])            # left of the outward direction
            base = hit + d * 0.6
            tip = hit + d * (t_hit - 1.0)
            pl.poly([tuple(base - w * isl_b), tuple(base - w * isl_b * 0.4 - d * 0.35), tuple(base + w * isl_b * 0.4 - d * 0.35),
                     tuple(base + w * isl_b), tuple(tip + w * 0.25), tuple(tip + d * 0.35), tuple(tip - w * 0.25)],
                    "Kerb", kit.URB_SH)
        if not arrives:
            continue
        # give-way teeth across the entry: counter-clockwise of the divider, tips towards the waiting driver
        da, hw = 0.75 / r_out, 0.25 / r_out
        ang = th0 + (isl_b + 0.45) / r_out
        for _ in range(24):
            tipp = (r1 * math.cos(ang), r1 * math.sin(ang))
            if not inner.contains(Point((r1 + 0.3) * math.cos(ang), (r1 + 0.3) * math.sin(ang))):
                break
            pl.poly([(r0 * math.cos(ang - hw), r0 * math.sin(ang - hw)), tipp,
                     (r0 * math.cos(ang + hw), r0 * math.sin(ang + hw))], "MarkWhite")
            ang += da
    # central island: overrunnable apron, kerb, grass (a mini roundabout is all apron)
    apron = 1.5 if r_in >= 5.0 else (r_in if r_in < 2.5 else 1.0)
    pl.disc((0, 0), r_in, "Sidewalk", 0.03, n_ring)
    if r_in - apron > 0.8:
        pl.disc((0, 0), r_in - apron, "Kerb", 0.15, n_ring)
        pl.disc((0, 0), r_in - apron - 0.3, "Grass", 0.15, n_ring)
    _ports(pl, legs, c)
    sink = TileSink(T)
    pl.build(sink)
    emit_banks(sink, pl, xf, pv=pv, own=("R", rid))
    sink.flush()


def emit(net, terrain=None, progress=None, rails=None):
    """All parts of a solved network -> Tiles."""
    T = Tiles()
    for e in net.edges.values():
        e.mouth = [None, None]
    for j in net.junctions.values():
        for key, rule in mapping.junction_rules(net, j).items():
            net.edges[key[0]].mouth[key[1]] = rule
    pv = Pavements(net, rails)
    net.stats["pavement_m2"] = int(pv.road_m2)
    net.stats["overlap_m2"] = int(overlap_m2(pv))
    clearance(net, pv)
    plan_chambers(net)
    for e in net.edges.values():
        if not e.dead and hasattr(e, "z"):
            emit_edge(T, net, e, pv, terrain)
    for jid, j in net.junctions.items():
        emit_junction(T, net, jid, j, pv, terrain)
    for rid, rb in net.roundabouts.items():
        emit_roundabout(T, net, rid, rb, pv)
    net.stats["triangles"] = T.tris
    return T
