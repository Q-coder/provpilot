"""OSM ways -> network topology.

OSM splits a road wherever a tag changes and wherever a ramp touches it. The
network undoes that: an Edge runs from one real node to the next, however
many ways it is made of, and carries what changes along it (lanes, bridge,
tunnel) as spans. Nodes are

  Junction    roads meeting at grade; vertices closer together than a
              junction is wide are one junction
  Roundabout  a ring of junction=roundabout ways that fits a circle
  Attachment  a one-way road leaving or joining another at a shallow angle
              (motorway exit / entry, fork, merge): the main road runs
              through as ONE edge, the branch attaches to its side
"""
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np

from . import geom

RANK = {"motorway": 0, "trunk": 1, "primary": 2, "secondary": 3, "tertiary": 4,
        "motorway_link": 5, "trunk_link": 6, "primary_link": 7, "secondary_link": 8, "tertiary_link": 9,
        "unclassified": 10, "residential": 11, "living_street": 12, "service": 13}
CONTRACT_M = 22.0          # an edge between two junction vertices shorter than this is inside one junction
RING_MAX_R = 45.0          # a larger "roundabout" is a gyratory of ordinary one-way roads
Y_MAIN_DEV = math.radians(35.0)
Y_BRANCH_DEV = math.radians(60.0)


class Edge:
    def __init__(self, eid, a, b, pts, spans, oneway):
        self.id, self.a, self.b = eid, a, b
        self.raw = [tuple(p) for p in pts]
        self.spans = spans              # [(s0, s1, attrs)] in raw arclength
        self.oneway = oneway
        self.inner = []                 # [(raw arclength, vertex)] attachment vertices the edge runs through
        self.feats = []                 # [(raw arclength, 'crossing' | 'traffic_signals' | 'give_way' | 'stop')]
        self.node = [None, None]        # ("J"|"R", id) per end, or None (free end)

    def raw_len(self):
        return self.spans[-1][1]

    def cls(self):
        return min((sp[2]["cls"] for sp in self.spans), key=lambda c: RANK[c])

    def out_dir(self, end, reach=25.0):
        """Unit direction leaving the edge's end `end` along the edge."""
        p = np.array(self.raw if end == 0 else self.raw[::-1])
        s = geom.arclen(p)
        q, _ = geom.at(p, s, min(reach, s[-1]))
        d = q - p[0]
        return d / max(1e-9, math.hypot(d[0], d[1]))


class Network:
    def __init__(self):
        self.edges = {}
        self.junctions = {}      # id -> {"legs": [(eid, end)], "c": centre}
        self.roundabouts = {}    # id -> {"c", "r", "width", "legs": [(eid, end)], "ways": [...]}
        self.attachments = []    # {"branch": eid, "end": 0|1, "v": vertex, "main": eid, "s_raw": float, "type": "merge"|"diverge"}
        self.stats = defaultdict(int)


def _attrs(w):
    return {"cls": w["cls"], "lanes": w["lanes"], "width": w["width"], "bridge": w["bridge"], "tunnel": w["tunnel"],
            "layer": w["layer"], "way": w["id"], "oneway": w["oneway"], "maxspeed": w.get("maxspeed", 0.0),
            "sidewalk": w.get("sidewalk", ""), "lit": w.get("lit", False), "surface": w.get("surface", ""),
            "service": w.get("service", "")}


def _polylen(pts):
    return float(sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts[:-1], pts[1:])))


def build(ways) -> Network:
    net = Network()
    st = net.stats

    # ── roundabouts: rings of junction=roundabout ways that fit a circle ──
    ring_ways = [w for w in ways if w["roundabout"]]
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for w in ring_ways:
        for r in w["refs"][1:]:
            parent[find(r)] = find(w["refs"][0])
    groups = defaultdict(list)
    for w in ring_ways:
        groups[find(w["refs"][0])].append(w)
    ring_of = {}             # node ref -> roundabout id
    ring_way_ids = set()
    for g in groups.values():
        pts = np.array([p for w in g for p in w["pts"]])
        refs = [r for w in g for r in w["refs"]]
        if len(set(refs)) < 4:
            continue
        c, r, rms = geom.fit_circle(pts)
        closed = all(sum(1 for w in g for x in (w["refs"][0], w["refs"][-1]) if x == e) >= 2 or len(g) == 1 and g[0]["refs"][0] == g[0]["refs"][-1]
                     for w in g for e in (w["refs"][0], w["refs"][-1]))
        if r > RING_MAX_R or rms > 0.18 * r or not closed:
            st["rings_rejected"] += 1
            continue
        rid = len(net.roundabouts)
        lanes = max([w["lanes"] for w in g] + [1])
        net.roundabouts[rid] = {"c": c, "r": r, "lanes": lanes, "legs": [], "ways": [w["id"] for w in g],
                                "cls": min((w["cls"] for w in g), key=lambda x: RANK[x])}
        for x in refs:
            ring_of[x] = rid
        ring_way_ids.update(w["id"] for w in g)
    st["roundabouts"] = len(net.roundabouts)
    ways = [w for w in ways if w["id"] not in ring_way_ids]

    # ── split the ways at shared nodes ──
    use = defaultdict(int)
    for w in ways:
        for i, r in enumerate(w["refs"]):
            use[r] += 2 if i in (0, len(w["refs"]) - 1) else 1
        for r in set(w["refs"]):
            if w["refs"].count(r) > 1:
                use[r] += 2
    nid = 0
    ends = defaultdict(list)     # vertex -> [(eid, end)]

    def add_edge(a, b, pts, spans, oneway):
        nonlocal nid
        e = Edge(nid, a, b, pts, spans, oneway)
        net.edges[nid] = e
        ends[a].append((nid, 0))
        ends[b].append((nid, 1))
        nid += 1
        return e

    for w in ways:
        refs, pts = w["refs"], w["pts"]
        i0 = 0
        for i in range(1, len(refs)):
            if i == len(refs) - 1 or use[refs[i]] > 1 or refs[i] in ring_of:
                seg = pts[i0:i + 1]
                L = _polylen(seg)
                if L > 0.05:
                    ka = ("rb", ring_of[refs[i0]]) if refs[i0] in ring_of else refs[i0]
                    kb = ("rb", ring_of[refs[i]]) if refs[i] in ring_of else refs[i]
                    if not (ka == kb and isinstance(ka, tuple)):       # not a chord inside a ring
                        e = add_edge(ka, kb, seg, [(0.0, L, _attrs(w))], w["oneway"])
                        for k, kind in (w.get("feat") or {}).items():
                            k = int(k)
                            if i0 <= k <= i:
                                e.feats.append((_polylen(pts[i0:k + 1]), kind))
                i0 = i
    st["raw_pieces"] = len(net.edges)

    def unlink(eid, end):
        e = net.edges[eid]
        ends[e.a if end == 0 else e.b].remove((eid, end))

    def reverse(e):
        L = e.raw_len()
        unlink(e.id, 0); unlink(e.id, 1)
        e.raw.reverse()
        e.spans = [(L - s1, L - s0, at) for s0, s1, at in reversed(e.spans)]
        e.inner = [(L - s, v) for s, v in reversed(e.inner)]
        e.feats = [(L - s, k) for s, k in reversed(e.feats)]
        e.a, e.b = e.b, e.a
        ends[e.a].append((e.id, 0)); ends[e.b].append((e.id, 1))

    alias = {}
    inner_of = {}

    def join(e1, e2, v):
        """e1 (ending at v) + e2 (starting at v) -> e1."""
        L = e1.raw_len()
        unlink(e1.id, 1); unlink(e2.id, 0); unlink(e2.id, 1)
        e1.raw.extend(e2.raw[1:])
        e1.spans.extend((s0 + L, s1 + L, at) for s0, s1, at in e2.spans)
        e1.inner.extend((s + L, x) for s, x in e2.inner)
        e1.feats.extend((s + L, k) for s, k in e2.feats)
        for _s, x in e2.inner:
            inner_of[x] = e1.id
        e1.b = e2.b
        ends[e1.b].append((e1.id, 1))
        alias[e2.id] = e1.id
        del net.edges[e2.id]

    # ── dissolve the vertices OSM only needed for a tag change ──
    for v in list(ends):
        inc = ends[v]
        if len(inc) != 2 or isinstance(v, tuple) or inc[0][0] == inc[1][0]:
            continue
        (i1, n1), (i2, n2) = inc
        e1, e2 = net.edges[i1], net.edges[i2]
        if e1.oneway != e2.oneway:
            continue
        if e1.oneway:
            if n1 == n2:
                continue            # two one-way roads head on: leave it a node
            if n1 == 0:
                e1, e2 = e2, e1
        else:
            if n1 == 0:
                reverse(e1)
            if n2 == 1:
                reverse(e2)
        join(e1, e2, v)
        st["dissolved"] += 1

    # ── attachments: one-way Y nodes become "branch joins / leaves main" ──
    for v in list(ends):
        inc = ends[v]
        if len(inc) != 3 or isinstance(v, tuple) or len({i for i, _ in inc}) != 3:
            continue
        es = [(net.edges[i], n) for i, n in inc]
        if not all(e.oneway for e, _ in es):
            continue
        ins = [e for e, n in es if n == 1]
        outs = [e for e, n in es if n == 0]
        if len(ins) == 2 and len(outs) == 1:
            single, cands, typ = outs[0], ins, "merge"
        elif len(ins) == 1 and len(outs) == 2:
            single, cands, typ = ins[0], outs, "diverge"
        else:
            continue
        # travel directions at v
        d_single = single.out_dir(0) if typ == "merge" else -single.out_dir(1)
        dev = []
        for c in cands:
            d = -c.out_dir(1) if typ == "merge" else c.out_dir(0)
            dev.append(math.acos(max(-1.0, min(1.0, float(d @ d_single)))))
        sc = single.cls()

        def score(k):
            c = cands[k]
            cc = c.cls()
            lanes = max(sp[2]["lanes"] for sp in c.spans)
            return (0 if cc == sc else 1, RANK[cc], -lanes, dev[k])

        m = min((0, 1), key=score)
        b = 1 - m
        if dev[m] > Y_MAIN_DEV or dev[b] > Y_BRANCH_DEV or cands[b].raw_len() < 25.0:
            continue
        main, branch = cands[m], cands[b]
        if typ == "merge":
            s_v = main.raw_len()
            join(main, single, v)
            keep = main
        else:
            s_v = single.raw_len()
            join(single, main, v)
            keep = single
        keep.inner.append((s_v, v))
        keep.inner.sort(key=lambda x: x[0])
        inner_of[v] = keep.id
        net.attachments.append({"branch": branch.id, "end": 1 if typ == "merge" else 0, "v": v, "type": typ})
        st["attach_" + typ] += 1

    def resolve(i):
        while i in alias:
            i = alias[i]
        return i

    for a in net.attachments:
        a["branch"] = resolve(a["branch"])
        a["main"] = inner_of[a["v"]]
        a["s_raw"] = next(s for s, x in net.edges[a["main"]].inner if x == a["v"])
    net.attachments = [a for a in net.attachments if a["branch"] != a["main"]]
    attached = {(a["branch"], a["end"]) for a in net.attachments}

    # ── junctions: clusters of the remaining vertices ──
    jparent = {}

    def jfind(x):
        while jparent.setdefault(x, x) != x:
            jparent[x] = jparent[jparent[x]]
            x = jparent[x]
        return x

    def is_j(v):
        if isinstance(v, tuple):
            return False
        live = [(i, n) for i, n in ends[v] if (i, n) not in attached]
        return len(live) >= 2

    for e in list(net.edges.values()):
        if e.inner or e.raw_len() >= CONTRACT_M or e.a == e.b:
            continue
        if any(sp[2]["bridge"] or sp[2]["tunnel"] for sp in e.spans):
            continue                # a short bridge is a bridge, not the inside of a junction
        if any((e.id, n) in attached for n in (0, 1)):
            continue
        if is_j(e.a) and is_j(e.b) and len(ends[e.a]) >= 3 and len(ends[e.b]) >= 3:
            jparent[jfind(e.a)] = jfind(e.b)
            unlink(e.id, 0); unlink(e.id, 1)
            del net.edges[e.id]
            st["contracted"] += 1
    clusters = defaultdict(list)
    for v in list(ends):
        if not isinstance(v, tuple) and (is_j(v) or v in jparent):
            clusters[jfind(v)].append(v)
    for root, vs in clusters.items():
        legs = [(i, n) for v in vs for i, n in ends[v] if (i, n) not in attached]
        # a short loop inside the cluster is part of the junction
        seen = defaultdict(list)
        for i, n in legs:
            seen[i].append(n)
        for i, ns in seen.items():
            if len(ns) == 2 and net.edges[i].raw_len() < 60.0 and not net.edges[i].inner:
                legs = [(j, n) for j, n in legs if j != i]
                del net.edges[i]
                st["contracted"] += 1
        if len(legs) < 2:
            continue
        jid = len(net.junctions)
        pts = np.array([net.edges[i].raw[0 if n == 0 else -1] for i, n in legs])
        net.junctions[jid] = {"legs": legs, "c": pts.mean(axis=0)}
        for i, n in legs:
            net.edges[i].node[n] = ("J", jid)
    for v, inc in ends.items():
        if isinstance(v, tuple):
            for i, n in inc:
                if i in net.edges:
                    net.roundabouts[v[1]]["legs"].append((i, n))
                    net.edges[i].node[n] = ("R", v[1])
    # an attachment whose branch vanished (contracted) is dropped
    net.attachments = [a for a in net.attachments if a["branch"] in net.edges and a["main"] in net.edges]
    st["edges"] = len(net.edges)
    st["junctions"] = len(net.junctions)
    st["attachments"] = len(net.attachments)
    return net
