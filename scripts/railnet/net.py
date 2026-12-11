"""Track network: OSM rail ways -> tracks between nodes, smooth and evenly
sampled, and the choice of the tracks that belong to a route.

A *track* is a piece of an OSM way between two nodes where ways meet (a
switch, a crossing, the join of two ways). OSM maps every track on its own
and splits a way where a bridge or a tunnel begins, so a track is all
ground, all deck or all tube (`mode`).
"""
from __future__ import annotations

import heapq
import math
from collections import defaultdict

import numpy as np
import shapely

STEP = 5.0
GROUND, DECK, TUBE = 0, 1, 2
SERVICE_COST = {"": 1.0, "crossover": 1.6, "siding": 3.0, "yard": 4.0, "spur": 5.0}


class Track:
    def __init__(self, tid, way, a, b, raw):
        self.id, self.way, self.a, self.b = tid, way, a, b
        self.raw = np.asarray(raw, dtype=float)
        self.p = self.raw
        self.mode = GROUND
        self.attrs = {}
        self.z = None

    def finish(self):
        d = np.hypot(*np.diff(self.p, axis=0).T)
        self.s = np.concatenate(([0.0], np.cumsum(d)))
        t = np.gradient(self.p, axis=0)
        l = np.hypot(t[:, 0], t[:, 1])
        l[l < 1e-9] = 1.0
        t = t / l[:, None]
        self.nl = np.column_stack([-t[:, 1], t[:, 0]])          # unit left normals
        self.length = float(self.s[-1])


class Net:
    def __init__(self):
        self.tracks = {}
        self.nodes = defaultdict(list)       # ref -> [(track id, end 0 / 1)]
        self.node_info = {}
        self.stats = {}


def _catmull(p, before, after, step):
    """Centripetal Catmull-Rom through p with the neighbours' points as
    phantoms (so a line runs smoothly through a node), about every `step`."""
    n = len(p)
    ext = np.vstack([before if before is not None else 2 * p[0] - p[1], p, after if after is not None else 2 * p[-1] - p[-2]])
    out = [p[0]]
    for i in range(n - 1):
        p0, p1, p2, p3 = ext[i], ext[i + 1], ext[i + 2], ext[i + 3]
        d = [max(1e-6, math.sqrt(float(np.linalg.norm(b - a)))) for a, b in ((p0, p1), (p1, p2), (p2, p3))]
        t0, t1 = 0.0, d[0]
        t2 = t1 + d[1]
        t3 = t2 + d[2]
        k = max(1, int(math.ceil(float(np.linalg.norm(p2 - p1)) / step)))
        for j in range(1, k + 1):
            t = t1 + (t2 - t1) * j / k
            a1 = (t1 - t) / (t1 - t0) * p0 + (t - t0) / (t1 - t0) * p1
            a2 = (t2 - t) / (t2 - t1) * p1 + (t - t1) / (t2 - t1) * p2
            a3 = (t3 - t) / (t3 - t2) * p2 + (t - t2) / (t3 - t2) * p3
            b1 = (t2 - t) / (t2 - t0) * a1 + (t - t0) / (t2 - t0) * a2
            b2 = (t3 - t) / (t3 - t1) * a2 + (t - t1) / (t3 - t1) * a3
            out.append((t2 - t) / (t2 - t1) * b1 + (t - t1) / (t2 - t1) * b2)
    return np.array(out)


def _resample(p, step):
    d = np.hypot(*np.diff(p, axis=0).T)
    s = np.concatenate(([0.0], np.cumsum(d)))
    L = s[-1]
    n = max(1, int(round(L / step)))
    t = np.linspace(0.0, L, n + 1)
    out = np.column_stack([np.interp(t, s, p[:, 0]), np.interp(t, s, p[:, 1])])
    out[0], out[-1] = p[0], p[-1]
    return out


def _dedupe(pts, refs):
    keep = [0]
    for i in range(1, len(pts)):
        if math.hypot(pts[i][0] - pts[keep[-1]][0], pts[i][1] - pts[keep[-1]][1]) > 0.05:
            keep.append(i)
    return [pts[i] for i in keep], [refs[i] for i in keep]


def build(data):
    """Net of every rail way in `data` (railnet.osm.load)."""
    net = Net()
    count = defaultdict(int)
    for w in data["tracks"]:
        for i, r in enumerate(w["refs"]):
            count[r] += 2 if i in (0, len(w["refs"]) - 1) else 1
    hard = {int(r) for r, n in data["nodes"].items() if n["kind"] in ("switch", "railway_crossing", "buffer_stop")}
    tid = 0
    for w in data["tracks"]:
        pts, refs = _dedupe(w["pts"], w["refs"])
        if len(pts) < 2:
            continue
        cut = [0] + [i for i in range(1, len(refs) - 1) if count[refs[i]] >= 2 or refs[i] in hard] + [len(refs) - 1]
        for a, b in zip(cut, cut[1:]):
            t = Track(tid, w["id"], refs[a], refs[b], pts[a:b + 1])
            t.mode = TUBE if w["tunnel"] else (DECK if w["bridge"] else GROUND)
            t.attrs = {k: w[k] for k in ("usage", "service", "electrified", "viaduct", "structure", "layer", "name", "covered", "cutting", "track_ref")}
            net.tracks[tid] = t
            net.nodes[t.a].append((tid, 0))
            net.nodes[t.b].append((tid, 1))
            tid += 1
    net.node_info = {int(r): n for r, n in data["nodes"].items()}
    return net


def smooth(net, step=STEP):
    """Spline every track through its OSM points, running on into the
    neighbour that continues it at each end; then sample it evenly."""
    def phantom(t, end):
        ref = t.a if end == 0 else t.b
        here = t.raw[0] if end == 0 else t.raw[-1]
        inward = (t.raw[1] if end == 0 else t.raw[-2]) - here
        best, bang = None, math.radians(25.0)
        for oid, oend in net.nodes[ref]:
            if oid == t.id:
                continue
            o = net.tracks[oid]
            q = o.raw[1] if oend == 0 else o.raw[-2]
            v = q - here
            c = float(np.dot(-inward, v) / max(1e-9, np.linalg.norm(inward) * np.linalg.norm(v)))
            ang = math.acos(max(-1.0, min(1.0, c)))
            if ang < bang:
                best, bang = q, ang
        return best

    for t in net.tracks.values():
        if len(t.raw) >= 2:
            t.p = _resample(_catmull(t.raw, phantom(t, 0), phantom(t, 1), step / 2.0), step)
        t.finish()


def _station_node(net, pos, reach=250.0):
    best, bd = None, reach
    for t in net.tracks.values():
        if t.attrs["service"] in ("yard", "spur"):
            continue
        d = np.hypot(t.raw[:, 0] - pos[0], t.raw[:, 1] - pos[1])
        k = int(np.argmin(d))
        if d[k] < bd:
            best, bd = (t.a if k < len(d) / 2 else t.b), float(d[k])
    return best


def route(net, a, b):
    """Track ids of the cheapest path between two node refs (main tracks
    count their length, sidings and yard tracks several times it)."""
    dist, prev = {a: 0.0}, {}
    heap = [(0.0, a)]
    while heap:
        d, u = heapq.heappop(heap)
        if u == b:
            break
        if d > dist.get(u, float("inf")):
            continue
        for tid, end in net.nodes[u]:
            t = net.tracks[tid]
            v = t.b if end == 0 else t.a
            L = float(np.hypot(*np.diff(t.raw, axis=0).T).sum())
            nd = d + L * SERVICE_COST.get(t.attrs["service"], 3.0)
            if nd < dist.get(v, float("inf")):
                dist[v], prev[v] = nd, (u, tid)
                heapq.heappush(heap, (nd, v))
    if b not in prev and a != b:
        return None
    out, u = [], b
    while u != a:
        u, tid = prev[u]
        out.append(tid)
    return out[::-1]


def select(net, data, routes, reach=250.0, keep_ways=()):
    """Keep the tracks within `reach` of the routes; a route is a list of
    station names, joined by the cheapest path. Tracks of the OSM ways in
    `keep_ways` are kept wherever they are. Returns the route zone."""
    keep_ways = set(keep_ways)
    by_name = {}
    for s in data["stations"]:
        by_name.setdefault(s["name"], s["pos"])
    lines = []
    for names in routes:
        refs = []
        for nm in names:
            if nm not in by_name:
                raise SystemExit(f"station not found in the OSM data: {nm}")
            r = _station_node(net, by_name[nm])
            if r is None:
                raise SystemExit(f"no track near station {nm}")
            refs.append(r)
        for a, b, na, nb in zip(refs, refs[1:], names, names[1:]):
            ids = route(net, a, b)
            if ids is None:
                raise SystemExit(f"no rail connection {na} - {nb}")
            L = 0.0
            for tid in ids:
                t = net.tracks[tid]
                lines.append(shapely.LineString(t.raw))
                L += float(np.hypot(*np.diff(t.raw, axis=0).T).sum())
            print(f"  route {na} - {nb}: {L / 1000:.1f} km, {len(ids)} tracks")
    zone = shapely.union_all(shapely.buffer(np.array(lines, dtype=object), reach))
    shapely.prepare(zone)
    keep = {tid for tid, t in net.tracks.items() if t.way in keep_ways or shapely.intersects(zone, shapely.LineString(t.raw))}
    keep |= _links(net, keep)
    net.tracks = {k: v for k, v in net.tracks.items() if k in keep}
    nodes = defaultdict(list)
    for t in net.tracks.values():
        nodes[t.a].append((t.id, 0))
        nodes[t.b].append((t.id, 1))
    net.nodes = nodes
    return zone


def _links(net, keep, limit=3000.0):
    """Tracks that were not kept but join two kept ones over less than `limit`
    metres: the short stretch abroad between a border and a station of a route
    (the Rhine bridge from Koblenz into its bay track at Waldshut), a loop
    that leaves a route's zone and comes back."""
    out = set()
    edge = [n for n, legs in net.nodes.items() if any(t in keep for t, _e in legs) and any(t not in keep for t, _e in legs)]
    kept_node = {n for n, legs in net.nodes.items() if any(t in keep for t, _e in legs)}
    for a in edge:
        dist, prev = {a: 0.0}, {}
        heap = [(0.0, a)]
        while heap:
            d, u = heapq.heappop(heap)
            if d > dist.get(u, float("inf")):
                continue
            if u != a and u in kept_node:
                while u != a:
                    u, tid = prev[u]
                    out.add(tid)
                continue
            for tid, end in net.nodes[u]:
                if tid in keep:
                    continue
                t = net.tracks[tid]
                v = t.b if end == 0 else t.a
                nd = d + float(np.hypot(*np.diff(t.raw, axis=0).T).sum())
                if nd <= limit and nd < dist.get(v, float("inf")):
                    dist[v], prev[v] = nd, (u, tid)
                    heapq.heappush(heap, (nd, v))
    if out:
        print(f"  {len(out)} more tracks kept: short links between kept tracks")
    return out


def chains(net, max_dev_deg=14.0):
    """Tracks joined end to end where one runs straight on into the next
    (through a way join, along the through route of a switch):
    [[(track id, reversed)]]. Catenary and structures follow chains."""
    link = {}
    for ref, legs in net.nodes.items():
        dirs = []
        for tid, end in legs:
            t = net.tracks[tid]
            k = min(2, len(t.p) - 1)
            v = (t.p[k] - t.p[0]) if end == 0 else (t.p[-1 - k] - t.p[-1])
            dirs.append(v / max(1e-9, float(np.linalg.norm(v))))
        pairs = []
        for i in range(len(legs)):
            for j in range(i + 1, len(legs)):
                c = float(np.dot(dirs[i], -dirs[j]))
                dev = math.degrees(math.acos(max(-1.0, min(1.0, c))))
                same = net.tracks[legs[i][0]].mode == net.tracks[legs[j][0]].mode
                if dev < max_dev_deg:
                    pairs.append((dev + (0.0 if same else 2.0), i, j))
        used = set()
        for _d, i, j in sorted(pairs):
            if i in used or j in used:
                continue
            used |= {i, j}
            link[legs[i]] = legs[j]
            link[legs[j]] = legs[i]
    out, seen = [], set()
    for tid in net.tracks:
        if tid in seen:
            continue
        # walk back to the chain's start
        cur, end = tid, 0
        guard = 0
        while (cur, end) in link and guard < 100000:
            nt, ne = link[(cur, end)]
            if nt == tid or nt in seen:
                break
            cur, end = nt, 1 - ne
            guard += 1
        ch = []
        start = cur
        rev = end == 1          # we arrived at `end` of cur looking backwards: travel from that end
        while True:
            if cur in seen:
                break
            seen.add(cur)
            ch.append((cur, rev))
            nxt = link.get((cur, 0 if rev else 1))
            if nxt is None or nxt[0] in seen or nxt[0] == start:
                break
            cur, rev = nxt[0], nxt[1] == 1
        out.append(ch)
    return out
