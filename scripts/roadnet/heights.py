"""One height solve for the whole network.

Every station is an unknown. The solve minimises, in one sparse least-squares
system,

  - the distance to the terrain (not on bridges or in tunnels),
  - the bending of every edge (a stiff motorway, a softer local road),

under ties that make the parts fit by construction: all ports of a junction
or roundabout share one height, a branch leaves its main road at the main's
height and slope, and where one road crosses another without a node the
upper one clears the lower one. A cutting or an approach ramp is not a
separate pass: it is what the stiff profiles do under those ties.
"""
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import spsolve

from . import geom, rails as railways

CLEARANCE_M = 5.6
TUBE_CLEARANCE_M = 7.5     # over the roadway of a tube: its vault, lining and some cover


def clearance_m(el, il):
    return TUBE_CLEARANCE_M if getattr(el, "tube", None) is not None and el.tube[il] else CLEARANCE_M
STIFF_M = {0: 120.0, 1: 100.0, 2: 70.0, 3: 60.0, 4: 60.0, 5: 60.0, 6: 60.0, 7: 50.0, 8: 50.0, 9: 50.0,
           10: 35.0, 11: 30.0, 12: 30.0, 13: 25.0}   # by class rank
GRADE_MAX = {0: 0.05, 1: 0.06, 2: 0.08, 3: 0.10, 4: 0.10, 5: 0.07, 6: 0.07, 7: 0.08, 8: 0.09, 9: 0.09,
             10: 0.12, 11: 0.14, 12: 0.14, 13: 0.16}


class System:
    def __init__(self, n):
        self.n = n
        self.r, self.c, self.v, self.b = [], [], [], []
        self.rows = 0

    def add(self, cols, coefs, rhs, w):
        for c, k in zip(cols, coefs):
            self.r.append(self.rows)
            self.c.append(c)
            self.v.append(k * w)
        self.b.append(rhs * w)
        self.rows += 1

    def solve(self):
        A = coo_matrix((self.v, (self.r, self.c)), shape=(self.rows, self.n)).tocsr()
        b = np.array(self.b)
        N = (A.T @ A).tocsc()
        return spsolve(N, A.T @ b)


def crossings(net):
    """[(edge a, station ia, edge b, station ib)] where two edges cross in
    plan away from their ends. An edge that ends at a junction or roundabout
    is followed on to the node's centre: a road crossed inside the node's
    area is crossed all the same (its height is the end station's, which the
    node holds)."""
    cell = 25.0
    grid = defaultdict(list)
    lines = {}
    for e in net.edges.values():
        if e.dead:
            continue
        pts, idx = [q for q in e.p], list(range(len(e.p)))
        for end in (0, 1):
            node = e.node[end]
            if node is None:
                continue
            obj = (net.junctions if node[0] == "J" else net.roundabouts).get(node[1])
            if obj is None:
                continue
            c = np.asarray(obj["c"], dtype=float)
            if end == 0:
                pts.insert(0, c)
                idx.insert(0, 0)
            else:
                pts.append(c)
                idx.append(len(e.p) - 1)
        lines[e.id] = (pts, idx)
        for i in range(len(pts) - 1):
            a, b = pts[i], pts[i + 1]
            for gx in range(int(min(a[0], b[0]) // cell), int(max(a[0], b[0]) // cell) + 1):
                for gy in range(int(min(a[1], b[1]) // cell), int(max(a[1], b[1]) // cell) + 1):
                    grid[(gx, gy)].append((e, i))
    out, seen = [], set()
    for items in grid.values():
        for x in range(len(items)):
            e1, i = items[x]
            for y in range(x + 1, len(items)):
                e2, k = items[y]
                if e1 is e2 or (e1.id, i, e2.id, k) in seen:
                    continue
                seen.add((e1.id, i, e2.id, k))
                if any(a is not None and a == b for a in e1.node for b in e2.node):
                    continue                      # legs of one node meet there, they do not cross
                (p1, x1), (p2, x2) = lines[e1.id], lines[e2.id]
                p, pn, q, qn = p1[i], p1[i + 1], p2[k], p2[k + 1]
                r = geom.line_x(p, pn - p, q, qn - q)
                if r is None or not (0.0 <= r[0] <= 1.0 and 0.0 <= r[1] <= 1.0):
                    continue
                out.append((e1, x1[i] if r[0] < 0.5 else x1[i + 1], e2, x2[k] if r[1] < 0.5 else x2[k + 1]))
    return out


def level(e, i):
    return int(e.layer[i]) * 10 + (5 if e.bridge[i] else 0) - (5 if e.tunnel[i] else 0)


def solve(net, terrain, rails=None):
    """rails: the tracks of the rail bake (roadnet.rails.load): the roads
    clear them, pass under them or lie in the rail top where they cross."""
    edges = [e for e in net.edges.values() if not e.dead]
    base = {}
    n = 0
    for e in edges:
        base[e.id] = n
        n += len(e.p)
    jvar = {}
    for jid in net.junctions:
        jvar[("J", jid)] = n
        n += 1
    for rid in net.roundabouts:
        jvar[("R", rid)] = n
        n += 1
    ground = np.zeros(n)
    for e in edges:
        g = np.array([terrain.sample(float(q[0]), float(q[1])) for q in e.p])
        bad = np.isnan(g)
        if bad.all():
            g[:] = 0.0
        elif bad.any():
            g[bad] = np.interp(np.nonzero(bad)[0], np.nonzero(~bad)[0], g[~bad])
        e.ground = g
        ground[base[e.id]:base[e.id] + len(g)] = g
    for key, v in jvar.items():
        obj = net.junctions[key[1]] if key[0] == "J" else net.roundabouts[key[1]]
        h = terrain.sample(float(obj["c"][0]), float(obj["c"][1]))
        ground[v] = 0.0 if math.isnan(h) else h

    def build(active, steep):
        S = System(n)
        for e in edges:
            b0 = base[e.id]
            m = len(e.p)
            stiff = STIFF_M[int(e.rank.min())]
            for i in range(m):
                free = e.bridge[i] or e.tunnel[i]
                # a tube runs between its portals whatever hill lies above
                S.add([b0 + i], [1.0], ground[b0 + i], 0.0005 if e.tube[i] else (0.03 if free else 1.0))
            for i in range(1, m - 1):
                h0, h1 = e.s[i] - e.s[i - 1], e.s[i + 1] - e.s[i]
                if h0 < 1e-6 or h1 < 1e-6:
                    continue
                hm = (h0 + h1) / 2
                # second derivative, scaled so the weight is a length (m)
                S.add([b0 + i - 1, b0 + i, b0 + i + 1], [1 / (h0 * hm), -(1 / (h0 * hm) + 1 / (h1 * hm)), 1 / (h1 * hm)], 0.0,
                      stiff * stiff * math.sqrt(hm / geom.STEP))
            for i in range(m - 1):
                if e.s[i + 1] - e.s[i] < 1e-6:
                    S.add([b0 + i, b0 + i + 1], [1.0, -1.0], 0.0, 300.0)      # a doubled station is one point
            for end in (0, 1):
                node = e.node[end]
                i = 0 if end == 0 else m - 1
                if node is not None and node in jvar:
                    S.add([b0 + i, jvar[node]], [1.0, -1.0], 0.0, 100.0)
                    # and it arrives level: the junction is a plane, not a kink
                    k = 1 if end == 0 else m - 2
                    if 0 <= k < m:
                        S.add([b0 + i, b0 + k], [1.0, -1.0], 0.0, 3.0)
        for key, v in jvar.items():
            S.add([v], [1.0], ground[v], 1.0)
        # a branch rides on its main's surface where the two pavements touch
        for M in edges:
            for z in M.zones:
                B = net.edges.get(z["branch"])
                if B is None or B.dead:
                    continue
                mb, bb = base[M.id], base[B.id]
                order = range(len(B.p)) if z["bend"] == 0 else range(len(B.p) - 1, -1, -1)
                for cnt, i in enumerate(order):
                    if cnt >= 14:
                        break
                    s_m, off, _d = geom.project(M.p, M.s, B.p[i])
                    gap = abs(off) - abs(z["qe"]) - z["pi"]
                    if cnt > 0 and gap > 4.0:
                        break
                    k = int(np.searchsorted(M.s, s_m))
                    k = min(max(k, 1), len(M.s) - 1)
                    f = (s_m - M.s[k - 1]) / max(1e-6, M.s[k] - M.s[k - 1]) if M.s[k] > M.s[k - 1] else 0.0
                    w = 100.0 if cnt == 0 else 30.0 / (1.0 + max(0.0, gap))
                    S.add([bb + i, mb + k - 1, mb + k], [1.0, -(1 - f), -f], 0.0, w)
        for (eu, iu, el, il) in active:
            S.add([base[eu.id] + iu, base[el.id] + il], [1.0, -1.0], clearance_m(el, il), 40.0)
        for (a, b), (h, g) in steep.items():
            S.add([b, a], [1.0 / h, -1.0 / h], g, 25.0 * h)
        for var, h in rail_level:
            S.add([var], [1.0], h, 60.0)
        for var, h in rail_active:
            S.add([var], [1.0], h, 40.0)
        return S

    # the railways: a level crossing always holds, over / under only where the road came out too close
    rail_level, rail_cand, rail_active = [], [], []
    for e, i, kind, h in railways.crossings(net, rails or [], level):
        if kind == "level":
            rail_level.append((base[e.id] + i, h))
        else:
            rail_cand.append((base[e.id] + i, h, kind))

    cand = []
    for e1, i, e2, k in crossings(net):
        l1, l2 = level(e1, i), level(e2, k)
        if l1 == l2:
            continue
        cand.append((e1, i, e2, k) if l1 > l2 else (e2, k, e1, i))
    active = []
    steep = {}             # (var a, var b) -> (spacing, grade to hold): the segments that came out too steep
    z = None
    for _it in range(8):
        z = build(active, steep).solve()
        new = [c for c in cand if c not in active and z[base[c[0].id] + c[1]] - z[base[c[2].id] + c[3]] < clearance_m(c[2], c[3]) - 0.05]
        active.extend(new)
        held = {v for v, _h in rail_active}
        new_rail = [(v, h) for v, h, kind in rail_cand if v not in held and ((z[v] < h - 0.05) if kind == "over" else (z[v] > h + 0.05))]
        rail_active.extend(new_rail)
        more = len(new_rail)
        for e in edges:
            b0 = base[e.id]
            cap = GRADE_MAX[int(e.rank.min())]
            ds = np.diff(e.s)
            for i in np.nonzero(ds > 1e-6)[0]:
                g = (z[b0 + i + 1] - z[b0 + i]) / ds[i]
                if abs(g) > cap * 1.03 and (b0 + i, b0 + i + 1) not in steep:
                    steep[(b0 + i, b0 + i + 1)] = (float(ds[i]), math.copysign(cap, g))
                    more += 1
        if not new and not more:
            break
    net.stats["steep_held"] = len(steep)
    for e in edges:
        e.z = z[base[e.id]:base[e.id] + len(e.p)].copy()
    for key, v in jvar.items():
        (net.junctions if key[0] == "J" else net.roundabouts)[key[1]]["z"] = float(z[v])
    net.stats["rail_crossings"] = len(rail_cand) + len(rail_level)
    net.stats["rail_level_crossings"] = len(rail_level)
    net.stats["rail_crossings_held"] = len(rail_active)
    net.stats["crossings"] = len(cand)
    net.stats["crossings_active"] = len(active)
    worst = 0.0
    for e in edges:
        ds = np.diff(e.s)
        ok = ds > 1.0
        if ok.any():
            worst = max(worst, float(np.abs(np.diff(e.z)[ok] / ds[ok]).max()))
    net.stats["max_grade_pct"] = round(worst * 100.0, 1)
    return net
