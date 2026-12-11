"""Network topology -> plan geometry of every part.

Each edge gets stations (5 m) with a right normal and four offsets across:
pavement edge left, lane band left, lane band right, pavement edge right
(metres right of the axis; the band is where the lanes are, its two sides
are the edge lines). Parts never overlap:

  - an attachment (exit / entry / fork / merge) is built in the MAIN road's
    own coordinates: the branch's last stretch is main(s) + offset(s), the
    main's pavement edge is the branch's outer edge from the nose on, so the
    two meet in one cross-section (the port) and the lane and taper are a
    widening of the main, not a second pavement on top of it;
  - a junction cuts every leg back to a port and fills the area between the
    ports with one polygon whose kerbs are tangent to the legs' edges;
  - a roundabout is a circle; its legs end at ports and flare into the ring.
"""
from __future__ import annotations

import math

import numpy as np
from shapely.geometry import Point, Polygon
from shapely.ops import unary_union

from . import geom, mapping
from .graph import RANK, Network

SIGMA_M = {"motorway": 25.0, "trunk": 20.0, "primary": 10.0, "secondary": 8.0, "tertiary": 8.0,
           "motorway_link": 12.0, "trunk_link": 12.0, "primary_link": 8.0, "secondary_link": 8.0, "tertiary_link": 8.0,
           "unclassified": 6.0, "residential": 5.0, "living_street": 5.0, "service": 4.0}
ARRAYS = ("p", "s", "nr", "eL", "bL", "bR", "eR", "lanes", "bridge", "tunnel", "tube", "layer", "way", "rank", "sec")


def profile(at, oneway):
    """(paved margin left, band width, paved margin right, lanes) of a span:
    the numbers of its kit section (mapping.py decides which)."""
    rs = mapping.section(mapping.section_id(at, oneway))
    return rs["ml"], rs["band"], rs["mr"], rs["lanes"]


def mark_tubes(e):
    """Spans of a tunnel long enough to be drawn as a tube get `tube`
    (mapping.MIN_TUBE_M over consecutive tunnel spans): their section is
    the tunnel's. Shorter ones (an underpass, a building passage) stay
    open road."""
    k, n = 0, len(e.spans)
    while k < n:
        if not e.spans[k][2].get("tunnel"):
            k += 1
            continue
        m = k
        while m + 1 < n and e.spans[m + 1][2].get("tunnel"):
            m += 1
        if e.spans[m][1] - e.spans[k][0] >= mapping.MIN_TUBE_M:
            for q in range(k, m + 1):
                s0, s1, at = e.spans[q]
                e.spans[q] = (s0, s1, dict(at, tube=True))
        k = m + 1


def span_at(e, raw_s):
    for s0, s1, at in e.spans:
        if raw_s <= s1 + 1e-6:
            return at
    return e.spans[-1][2]


def eff_lanes(e):
    return min(profile(sp[2], e.oneway)[3] for sp in e.spans)


def offsets(e, at, lanes=None):
    """(pavement left, band left, band right, pavement right, lanes) of a
    span. A one-way road keeps its LEFT edge line where it is and gains or
    loses lanes on the right; a two-way road is symmetric."""
    vl, band, sr, ln = profile(at, e.oneway)
    lw = band / ln
    if lanes is not None:
        ln = max(1, lanes)
        band = ln * lw
    if e.oneway:
        bL = -e.n0 * lw / 2
        return bL - vl, bL, bL + band, bL + band + sr, ln
    w = vl + band + sr
    return -w / 2, -w / 2 + vl, -w / 2 + vl + band, w / 2, ln


def fill_arrays(e):
    """Per-station offsets and flags from the spans (by fraction of length)."""
    n = len(e.p)
    e.s = geom.arclen(e.p)
    e.nr = geom.rights(e.p)
    # where each station lies along the OSM line (a bridge is 30 m long: by
    # position, not by fraction of a length the smoothing has changed)
    rp = np.array(e.raw)
    rs = geom.arclen(rp)
    est = e.s / max(1e-6, e.s[-1]) * rs[-1]
    raw = np.empty(n)
    for i in range(n):
        lo, hi = np.searchsorted(rs, est[i] - 80.0), np.searchsorted(rs, est[i] + 80.0)
        lo, hi = max(0, lo - 1), min(len(rp), hi + 1)
        if hi - lo < 2:
            raw[i] = est[i]
        else:
            raw[i] = rs[lo] + geom.project(rp[lo:hi], rs[lo:hi] - rs[lo], e.p[i])[0]
    raw = np.maximum.accumulate(raw)
    eL, bL, bR, eR = (np.zeros(n) for _ in range(4))
    lanes, bridge, tunnel, layer, way, rank, sec = (np.zeros(n, dtype=np.int64) for _ in range(7))
    tube = np.zeros(n, dtype=np.int64)
    for i in range(n):
        at = span_at(e, raw[i])
        ln = None
        for lo, hi, cap in e.aux:
            if lo - 1e-6 <= e.s[i] <= hi + 1e-6:
                ln = min(profile(at, e.oneway)[3] if ln is None else ln, cap)
        eL[i], bL[i], bR[i], eR[i], lanes[i] = offsets(e, at, ln)
        bridge[i], tunnel[i], layer[i], way[i], rank[i] = at["bridge"], at["tunnel"], at["layer"], at["way"], RANK[at["cls"]]
        sec[i] = mapping.section_id(at, e.oneway)
        tube[i] = 1 if at.get("tube") else 0
    for a in (eL, bL, bR, eR):
        a[:] = geom.smooth1d(a, 12.0)            # a lane count change is a taper, not a step
    e.eL, e.bL, e.bR, e.eR = eL, bL, bR, eR
    e.lanes, e.bridge, e.tunnel, e.layer, e.way, e.rank, e.sec = lanes, bridge, tunnel, layer, way, rank, sec
    e.tube = tube
    # node features (crossings, signals, signs) at their station
    e.feat_s = [(float(np.interp(rs_f, raw, e.s)), kind) for rs_f, kind in e.feats]


def insert_station(e, sv):
    """Index of a station at arclength sv (interpolated in when missing)."""
    i = int(np.searchsorted(e.s, sv))
    for j in (i - 1, i):
        if 0 <= j < len(e.s) and abs(e.s[j] - sv) < 0.05:
            return j
    i = min(max(i, 1), len(e.s) - 1)
    f = (sv - e.s[i - 1]) / max(1e-9, e.s[i] - e.s[i - 1])
    for name in ARRAYS:
        a = getattr(e, name)
        if a.dtype.kind == "f":
            v = a[i - 1] + (a[i] - a[i - 1]) * f
        else:
            v = a[i - 1] if f < 0.5 else a[i]
        setattr(e, name, np.insert(a, i, v, axis=0))
    nr = e.nr[i]
    e.nr[i] = nr / max(1e-9, math.hypot(nr[0], nr[1]))
    return i


def duplicate_station(e, i):
    for name in ARRAYS:
        a = getattr(e, name)
        setattr(e, name, np.insert(a, i, a[i], axis=0))


def crop(e, s0, s1):
    i0, i1 = insert_station(e, s0), None
    i1 = insert_station(e, s1)
    for name in ARRAYS:
        setattr(e, name, getattr(e, name)[i0:i1 + 1])


def edge_xy(e, off):
    """Points at offset `off` (array or scalar) right of the axis."""
    off = np.broadcast_to(off, (len(e.p),))
    return e.p + e.nr * off[:, None]


def smoothstep(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


# ── attachments ─────────────────────────────────────────────────────────────
def plan_attachment(net, a):
    """Rebuild the branch's last stretch in the main's coordinates and return
    the zone the main has to widen over, or None when the shapes do not fit
    (the branch then simply ends at the main's edge)."""
    M, B = net.edges[a["main"]], net.edges[a["branch"]]
    merge = a["type"] == "merge"
    sig = -1.0 if merge else 1.0            # along the main, away from the node on the branch's side
    Ms = geom.arclen(M.p)
    bp = B.p[::-1] if a["end"] == 1 else B.p
    s_v, _o, _d = geom.project(M.p, Ms, bp[0])
    to_raw = M.raw_len() / max(1e-6, Ms[-1])
    at_m = span_at(M, min(max(s_v + sig * 5.0, 0.0), Ms[-1]) * to_raw)        # the main beside the free branch
    at_lane = span_at(M, min(max(s_v - sig * 5.0, 0.0), Ms[-1]) * to_raw)     # the main where the lane is
    at_b = B.spans[-1][2] if a["end"] == 1 else B.spans[0][2]
    bvl, bband, bsr, _bl = profile(at_b, True)
    bw = bvl + bband + bsr
    # side of the branch: where it is 40 m out
    k40 = min(len(bp) - 1, 8)
    _s, off40, _d = geom.project(M.p, Ms, bp[k40])
    side = 1.0 if off40 > 0 else -1.0
    m_eL, m_bL, m_bR, m_eR, ln_far = offsets(M, at_m)
    b_eL, b_bL, b_bR, b_eR, _n = offsets(B, at_b)
    ln_lane = profile(at_lane, True)[3]
    if side > 0:
        qb, qe = m_bR, m_eR                        # main: edge line, pavement edge on the branch's side
        bi, pi, bo, po = -b_bL, -b_eL, b_bR, b_eR  # branch: inner (left) line / edge, outer (right)
    else:
        qb, qe = -m_bL, -m_eL
        bi, pi, bo, po = b_bR, b_eR, -b_bL, -b_eL
    # OSM counts an auxiliary lane (deceleration lane, weaving lane) into the
    # main's lanes. It belongs to the attachment: find how far it runs.
    aux_to = None
    if side > 0 and ln_lane > ln_far:
        spans = M.spans if sig < 0 else M.spans[::-1]
        raw_v = s_v * to_raw
        aux_raw = raw_v
        for s0, s1, at in spans:
            inside = (s1 > raw_v + 1.0) if sig < 0 else (s0 < raw_v - 1.0)
            if not inside:
                continue
            if profile(at, True)[3] <= ln_far:
                break
            aux_raw = s1 if sig < 0 else s0
        aux_to = aux_raw / to_raw
        M.aux.append((min(s_v, aux_to), max(s_v, aux_to), ln_far))
    o_tip = qb + bi
    o_nose = qe + pi
    bt = geom.tangents(bp)
    main_mw = at_m["cls"] in ("motorway", "trunk")
    # P1: where the branch is its own road again (clear of the main, or turning away)
    k1 = None
    last = None
    s_prev = s_v
    for k in range(1, len(bp)):
        s_k, off, _d = geom.project(M.p, Ms, bp[k])
        if sig * (s_k - s_prev) < 0.5 or abs(s_k - s_v) > 600.0:
            break
        _q, mt = geom.at(M.p, Ms, s_k)
        dev = math.acos(max(-1.0, min(1.0, float(bt[k] @ mt) * sig)))
        s_prev = s_k
        o_k = side * off
        last = (k, s_k, o_k)
        if k * geom.STEP >= 30.0 and o_k >= o_nose + 1.5 and (o_k >= o_tip + 8.0 or dev > math.radians(15.0)):
            k1 = last
            break
    if k1 is None:
        k1 = last
    if k1 is None or k1[2] < o_nose + 1.0:
        a["fail"] = "near k=%s of %d s_v=%.0f/%.0f o=%s need %.1f" % (None if last is None else last[0], len(bp), s_v, Ms[-1],
                                                                  None if last is None else round(last[2], 1), o_nose + 1.0)
        return None
    k, s_1, o_1 = k1
    R = 120.0 if main_mw else 45.0
    Lb = min(max(math.sqrt(4.0 * R * max(0.5, o_1 - o_tip)), 40.0), 220.0)
    room = (s_1 - 8.0) if sig > 0 else (Ms[-1] - 8.0 - s_1)
    Lb = min(Lb, room)
    if Lb < 20.0:
        a["fail"] = "room"
        return None
    s_tip = s_1 - sig * Lb
    q_tip, t_tip = geom.at(M.p, Ms, s_tip)
    P0 = q_tip + np.array([t_tip[1], -t_tip[0]]) * side * o_tip
    P1, T1 = bp[k], bt[k]
    chord = float(np.hypot(*(P1 - P0)))
    C = geom.bezier3(P0, P0 + sig * t_tip * 0.4 * chord, P1 - T1 * 0.4 * chord, P1, max(8, int(chord / 2.0)))
    proj = [geom.project(M.p, Ms, q) for q in C]
    xs_c = np.maximum.accumulate(np.array([sig * (pr[0] - s_tip) for pr in proj]))
    os_c = np.array([side * pr[1] for pr in proj])
    xs_c[0], os_c[0] = 0.0, o_tip
    above = np.nonzero(os_c >= o_nose)[0]
    if len(above) == 0 or above[0] == 0:
        a["fail"] = "nose"
        return None
    j = int(above[0])
    f = (o_nose - os_c[j - 1]) / max(1e-6, os_c[j] - os_c[j - 1])
    P_nose = C[j - 1] + (C[j] - C[j - 1]) * f
    s_nose = s_tip + sig * float(xs_c[j - 1] + (xs_c[j] - xs_c[j - 1]) * f)
    if merge:
        Lp, Lt = (150.0, 80.0) if main_mw else (30.0, 40.0)
    else:
        Lp, Lt = (80.0, 60.0) if main_mw else (20.0, 30.0)
    if aux_to is not None:
        Lp = max(0.0, -sig * (aux_to - s_tip))
        at_end = aux_to < 12.0 or aux_to > Ms[-1] - 12.0
        other = any(abs(sv / to_raw - aux_to) < 45.0 for sv, x in M.inner if x != a["v"])
        if at_end or other:
            Lp, Lt = Lp + (45.0 if other else 0.0), 0.0
    room = (s_tip - 2.0) if sig > 0 else (Ms[-1] - 2.0 - s_tip)
    if Lp + Lt > room:
        k_ = max(0.0, room) / (Lp + Lt)
        Lp, Lt = Lp * k_, Lt * k_
    wb = bband

    def offset(sv):
        """Branch axis offset (towards the branch's side) at main arclength sv."""
        x = sig * (np.asarray(sv, dtype=float) - s_tip)        # > 0: towards the free branch
        h = np.interp(x, xs_c, os_c)
        tap = smoothstep((-x - Lp) / max(1e-6, Lt)) * wb
        return np.where(x >= 0, h, o_tip - tap)

    built = geom.resample(np.vstack([[P_nose], C[j:]]), geom.STEP)
    new = np.vstack([built, bp[k + 1:]]) if k + 1 < len(bp) else built
    q_nose, t_nose = geom.at(M.p, Ms, float(s_nose))
    B.p = new[::-1].copy() if a["end"] == 1 else new
    B.port[a["end"]] = {"type": "attach", "normal": np.array([t_nose[1], -t_nose[0]]), "main": M.id, "side": side,
                        "inner_edge": q_nose + np.array([t_nose[1], -t_nose[0]]) * side * qe}
    s_far = s_nose
    s_end = s_tip - sig * (Lp + Lt)
    return {"side": side, "type": a["type"], "sig": sig, "s_far": s_far, "s_nose": s_nose, "s_tip": s_tip,
            "s_par": s_tip - sig * Lp, "s_end": s_end, "offset": offset, "bi": bi, "bo": bo, "po": po, "pi": pi,
            "qb": qb, "qe": qe, "branch": B.id, "bend": a["end"]}


def apply_zone(M, z):
    """Widen the main over the zone (nose .. end of taper); the nose station
    is doubled: narrow on the branch's side of it, wide on the lane's side."""
    lo, hi = sorted((z["s_nose"], z["s_end"]))
    lo, hi = max(lo, M.s[0]), min(hi, M.s[-1])
    if hi - lo < 1.0:
        return
    insert_station(M, lo)
    insert_station(M, hi)
    i_n = insert_station(M, min(max(z["s_nose"], M.s[0]), M.s[-1]))
    duplicate_station(M, i_n)
    # of the two copies, the one towards the zone is wide
    inside = (M.s >= lo - 1e-6) & (M.s <= hi + 1e-6)
    idx = np.nonzero(inside)[0]
    if z["s_nose"] <= z["s_end"]:
        idx = idx[idx != i_n]          # zone runs forward: first copy stays narrow
    else:
        idx = idx[idx != i_n + 1]
    outer = z["offset"](M.s[idx]) + z["po"]
    if z["side"] > 0:
        M.eR[idx] = np.maximum(M.eR[idx], outer)
    else:
        M.eL[idx] = np.minimum(M.eL[idx], -outer)
    z["i_range"] = None


# ── junctions ───────────────────────────────────────────────────────────────
def _leg(net, eid, end):
    e = net.edges[eid]
    p = e.p if end == 0 else e.p[::-1]
    s = geom.arclen(p)
    q, _ = geom.at(p, s, min(12.0, s[-1]))
    d = q - p[0]
    d = d / max(1e-9, math.hypot(d[0], d[1]))
    i = 0 if end == 0 else -1
    # offsets to the left / right of the OUTWARD direction
    if end == 0:
        left, right = -e.eL[i], e.eR[i]
    else:
        left, right = e.eR[i], -e.eL[i]
    return {"e": e, "end": end, "a": p[0].copy(), "d": d, "left": left, "right": right, "len": s[-1]}


def plan_junction(net, j):
    legs = [_leg(net, i, n) for i, n in j["legs"]]
    c = j["c"]
    legs.sort(key=lambda l: math.atan2(l["a"][1] + l["d"][1] * 15 - c[1], l["a"][0] + l["d"][0] * 15 - c[0]))
    n = len(legs)
    fillet = 5.0
    setback = [2.5] * n
    for i in range(n):
        if n < 2:
            break
        a, b = legs[i], legs[(i + 1) % n]            # b is counter-clockwise of a
        if n == 2 and i == 1:
            pass
        la = np.array([-a["d"][1], a["d"][0]])       # left of a's outward direction
        rb = np.array([b["d"][1], -b["d"][0]])       # right of b's outward direction
        pa = a["a"] + la * a["left"]
        pb = b["a"] + rb * b["right"]
        x = geom.line_x(pa, a["d"], pb, b["d"])
        turn = math.acos(max(-1.0, min(1.0, float(-(a["d"] @ b["d"])))))   # 0 = straight through
        if x is None or turn < math.radians(12.0):
            continue
        ta, tb = x
        r = fillet * min(1.0, turn / math.radians(60.0))
        if ta > -1.0:
            setback[i] = max(setback[i], ta + r)
        if tb > -1.0:
            setback[(i + 1) % n] = max(setback[(i + 1) % n], tb + r)
    for i, l in enumerate(legs):
        e = l["e"]
        other = e.port[1 - l["end"]]
        cap = l["len"] * (0.45 if e.node[1 - l["end"]] is not None or other else 0.8)
        # never back into a bridge or tunnel: the structure is the edge's, not the junction's
        st_free = e.bridge.astype(bool) | e.tunnel.astype(bool)
        if l["end"] == 1:
            st_free = st_free[::-1]
        hit = np.nonzero(st_free)[0]
        if len(hit):
            s_from_end = e.s - e.s[0] if l["end"] == 0 else e.s[-1] - e.s[::-1]
            cap = min(cap, max(1.0, float(s_from_end[hit[0]]) - 2.0))
        l["t"] = max(0.5, min(setback[i], 26.0, cap))
        e.port[l["end"]] = {"type": "junction", "t": l["t"], "j": j}
    j["sorted"] = [(l["e"].id, l["end"]) for l in legs]


def plan_roundabout(net, rb):
    lanes = max(1, rb["lanes"])
    w = max(6.5, 4.5 * lanes + 1.5)
    r = max(rb["r"], w / 2 + 2.5)
    rb["r_in"], rb["r_out"] = r - w / 2, r + w / 2
    for i, n in rb["legs"]:
        e = net.edges[i]
        p = e.p if n == 0 else e.p[::-1]
        s = geom.arclen(p)
        d = np.hypot(p[:, 0] - rb["c"][0], p[:, 1] - rb["c"][1])
        target = rb["r_out"] + 7.0
        k = np.nonzero(d >= target)[0]
        if len(k) == 0 or k[0] == 0:
            t = min(s[-1] * 0.45, 10.0)
        else:
            k = int(k[0])
            f = (target - d[k - 1]) / max(1e-6, d[k] - d[k - 1])
            t = s[k - 1] + (s[k] - s[k - 1]) * f
        other_busy = e.node[1 - n] is not None
        t = min(t, s[-1] * (0.45 if other_busy else 0.8))
        # never back into a bridge or tunnel: the structure is the edge's, not the roundabout's
        st = e.bridge.astype(bool) | e.tunnel.astype(bool)
        if n == 1:
            st = st[::-1]
        hit = np.nonzero(st)[0]
        if len(hit):
            s_from_end = e.s - e.s[0] if n == 0 else e.s[-1] - e.s[::-1]
            t = min(t, max(1.0, float(s_from_end[hit[0]]) - 2.0))
        e.port[n] = {"type": "roundabout", "t": float(t), "rb": rb}


def port_corners(e, end):
    """(left corner, right corner, outward direction, axis point) of the
    edge's end cross-section, left / right seen looking OUT of the node."""
    i = 0 if end == 0 else -1
    nr = e.nr[i]
    pl, pr = e.p[i] + nr * e.eL[i], e.p[i] + nr * e.eR[i]
    t = np.array([-nr[1], nr[0]])                 # travel direction
    if end == 0:
        return pl, pr, t, e.p[i]
    return pr, pl, -t, e.p[i]


def junction_in_tube(net, j):
    """Every leg arrives in a tube: the junction lies underground (a
    motorway exit inside a tunnel) and is built as a chamber."""
    legs = [(net.edges.get(i), end) for i, end in j.get("legs", ())]
    legs = [(e, end) for e, end in legs if e is not None and not e.dead and hasattr(e, "tube")]
    return len(legs) >= 2 and all(e.tube[0 if end == 0 else -1] for e, end in legs)


def junction_polygon(net, j):
    """Outline: every port, and between two ports a kerb tangent to both."""
    ring = []
    legs = j["sorted"]
    n = len(legs)
    corners = [port_corners(net.edges[i], end) for i, end in legs]
    for k in range(n):
        left, right, d, _ax = corners[k]
        nleft, nright, nd, _ = corners[(k + 1) % n]
        ring.append(right)
        ring.append(left)
        # kerb from this leg's left corner to the next leg's right corner
        x = geom.line_x(left, -d, nright, -nd)
        chord = float(np.hypot(*(nright - left)))
        if chord < 0.3:
            continue
        if x is not None and 0.2 < x[0] < 60.0 and 0.2 < x[1] < 60.0:
            ring.extend(geom.bezier2(left, left - d * x[0], nright)[1:-1])
        else:
            kk = 0.39 * chord
            ring.extend(geom.bezier3(left, left - d * kk, nright - nd * kk, nright)[1:-1])
    return np.array(ring)


def roundabout_polygons(net, rb):
    """(pavement polygon with the island as hole, island radius)."""
    c = Point(*rb["c"])
    outer = c.buffer(rb["r_out"], 48)
    parts = [outer]
    ca = rb["c"]
    for i, end in rb["legs"]:
        e = net.edges[i]
        left, right, d, ax = port_corners(e, end)
        flare = 5.0
        pts = [right]
        for corner, sgn in ((left, 1.0), (right, -1.0)):
            ang = math.atan2(corner[1] - ca[1], corner[0] - ca[0])
            dist = math.hypot(corner[0] - ca[0], corner[1] - ca[1])
            reach = max(1.0, dist - rb["r_out"])
            a2 = ang + sgn * (flare + 0.5 * reach) / rb["r_out"]
            touch = ca + rb["r_out"] * np.array([math.cos(a2), math.sin(a2)])
            tan = sgn * np.array([-math.sin(a2), math.cos(a2)])      # along the circle, away from the leg
            curve = geom.bezier3(corner, corner - d * reach * 0.8, touch - tan * reach * 0.8, touch, 10)
            if sgn > 0:
                left_curve = curve
            else:
                right_curve = curve
        poly = np.vstack([left_curve, ca + (right_curve[-1] - ca) * 0.5, right_curve[::-1]])
        pg = Polygon(poly)
        if not pg.is_valid:
            pg = pg.buffer(0)
        parts.append(pg)
    pave = unary_union(parts).difference(c.buffer(rb["r_in"], 48))
    return pave


# ── markings ────────────────────────────────────────────────────────────────
def _runs(mask):
    out, i, n = [], 0, len(mask)
    while i < n:
        if mask[i]:
            j = i
            while j + 1 < n and mask[j + 1]:
                j += 1
            if j > i:
                out.append((i, j))
            i = j + 1
        else:
            i += 1
    return out


def marking_lines(e):
    """[(kind, points, dash or None, heights)]: kind 'edge' | 'lane' |
    'centre' | 'gore'. Everything is derived from the band and the zones, so
    a line is drawn once and ends where the part ends."""
    out = []
    n = len(e.p)
    if n < 2:
        return out
    zz = getattr(e, "z", None)
    if zz is None:
        zz = np.zeros(n)

    def add(kind, idx, off, dash=None):
        idx = np.asarray(idx)
        if len(idx) >= 2:
            off = np.broadcast_to(off, (len(idx),))
            out.append((kind, e.p[idx] + e.nr[idx] * off[:, None], dash, zz[idx]))

    mw = int(e.rank.min()) <= 1
    lane_dash = (6.0, 12.0) if mw else (3.0, 6.0)
    solid_l = np.ones(n, dtype=bool)
    solid_r = np.ones(n, dtype=bool)
    for z in e.zones:
        lo, hi = sorted((z["s_tip"], z["s_end"]))
        m = (e.s > lo - 1e-6) & (e.s < hi + 1e-6)
        (solid_r if z["side"] > 0 else solid_l)[m] = False
    if e.oneway:
        for mask, off in ((solid_l, e.bL), (solid_r, e.bR)):
            for i, j in _runs(mask):
                add("edge", np.arange(i, j + 1), off[i:j + 1])
            for i, j in _runs(~mask):
                i0, j0 = max(0, i - 1), min(n - 1, j + 1)
                add("lane", np.arange(i0, j0 + 1), off[i0:j0 + 1], (3.0, 3.0))
        lw = float(np.median((e.bR - e.bL) / np.maximum(1, e.lanes)))
        for k in range(1, int(e.lanes.max())):
            mask = (e.bR - e.bL) > (k + 0.6) * lw
            for i, j in _runs(mask):
                add("lane", np.arange(i, j + 1), e.bL[i:j + 1] + k * lw, lane_dash)
    else:
        lanes = int(e.lanes.max())
        lined = int(e.rank.min()) <= 2
        allidx = np.arange(n)
        if lined and lanes >= 2:
            add("edge", allidx, e.bL)
            add("edge", allidx, e.bR)
        if lanes >= 2:
            add("centre", allidx, (e.bL + e.bR) / 2, None if lanes >= 4 else lane_dash)
            if lanes >= 4:
                for k in range(1, lanes):
                    if k * 2 != lanes:
                        add("lane", allidx, e.bL + (e.bR - e.bL) * k / lanes, lane_dash)
    for z in e.zones:
        sd = z["side"]
        lo, hi = sorted((z["s_nose"], z["s_end"]))
        idx = np.nonzero((e.s > lo - 1e-6) & (e.s < hi + 1e-6))[0]
        if len(idx) >= 2:
            add("edge", idx, sd * (z["offset"](e.s[idx]) + z["bo"]))
        lo, hi = sorted((z["s_nose"], z["s_tip"]))
        idx = np.nonzero((e.s > lo - 1e-6) & (e.s < hi + 1e-6))[0]
        if len(idx) >= 2:
            o = z["offset"](e.s[idx]) - z["bi"]
            add("edge", idx, sd * o)
            inner = e.p[idx] + e.nr[idx] * (sd * o)[:, None]
            band = e.p[idx] + e.nr[idx] * (sd * z["qb"])
            # chevrons across the gore, pointing at the tip
            for k in range(len(idx)):
                kk = k + (1 if z["sig"] > 0 else -1)
                if 0 <= kk < len(idx) and np.hypot(*(inner[kk] - band[kk])) > 0.8 and e.s[idx[k]] != e.s[idx[kk]]:
                    out.append(("gore", np.array([band[k], inner[kk]]), None, np.array([zz[idx[k]], zz[idx[kk]]])))
    return out


def separate_carriageways(net):
    """The two carriageways of a motorway are mapped as two lines, often
    closer together than the pavements are wide. Each station finds the
    opposite carriageway on its left and both move apart until a median fits."""
    MEDIAN = 2.5
    mw = [e for e in net.edges.values() if e.oneway and e.cls() in ("motorway", "trunk")]
    for e in mw:
        fill_arrays(e)
    cell = 40.0
    grid = {}
    for e in mw:
        t = geom.tangents(e.p)
        for i in range(len(e.p)):
            grid.setdefault((int(e.p[i, 0] // cell), int(e.p[i, 1] // cell)), []).append((e, i, t[i]))
    moved = 0
    pushes = {}
    for e in mw:
        t = geom.tangents(e.p)
        push = np.zeros(len(e.p))
        for i in range(len(e.p)):
            q = e.p[i]
            cx, cy = int(q[0] // cell), int(q[1] // cell)
            best = None
            for gx in (cx - 1, cx, cx + 1):
                for gy in (cy - 1, cy, cy + 1):
                    for o, k, ot in grid.get((gx, gy), ()):
                        if o is e or float(ot @ t[i]) > -0.7:
                            continue
                        d = o.p[k] - q
                        lat = float(d @ e.nr[i])
                        if lat >= 0.0 or abs(float(d @ t[i])) > 6.0:
                            continue               # the partner is on the left, abreast
                        if best is None or -lat < best[0]:
                            best = (-lat, o, k)
            if best is not None and best[0] < 40.0:
                need = -e.eL[i] - best[1].eL[best[2]] + MEDIAN
                if best[0] < need:
                    push[i] = (need - best[0]) / 2
        if push.any():
            r = 8
            dil = np.array([push[max(0, i - r):i + r + 1].max() for i in range(len(push))])
            pushes[e.id] = geom.smooth1d(dil, 30.0)
    for eid, push in pushes.items():
        e = net.edges[eid]
        e.p = e.p + e.nr * push[:, None]
        moved += int((push > 0.05).sum())
    net.stats["carriageway_stations_moved"] = moved


# ── driver ──────────────────────────────────────────────────────────────────
def build(net: Network):
    st = net.stats
    for e in net.edges.values():
        mark_tubes(e)
        cls = e.cls()
        p = geom.resample(geom.catmull(np.array(e.raw)), geom.STEP)
        e.p = geom.gauss_smooth(p, SIGMA_M[cls])
        e.port = [None, None]
        e.zones = []
        e.aux = []
        e.n0 = eff_lanes(e)
    separate_carriageways(net)
    # attachments: an edge is rebuilt as a branch before it is used as a main
    pending = list(net.attachments)
    as_branch = {}
    for a in pending:
        as_branch[a["branch"]] = as_branch.get(a["branch"], 0) + 1
    zones = []
    while pending:
        ready = [a for a in pending if as_branch.get(a["main"], 0) == 0] or pending[:1]
        for a in ready:
            z = plan_attachment(net, a)
            if z is None:
                st["attach_failed"] += 1
                # fall back: the branch ends on the main's edge, cut square
                B, M = net.edges[a["branch"]], net.edges[a["main"]]
                bp = B.p[::-1] if a["end"] == 1 else B.p
                Ms = geom.arclen(M.p)
                bs = geom.arclen(bp)
                t = bs[-1] * 0.8
                for k in range(len(bp)):
                    if geom.project(M.p, Ms, bp[k])[2] > 13.0:
                        t = bs[k]
                        break
                B.port[a["end"]] = {"type": "butt", "main": a["main"], "t": float(min(t, bs[-1] * 0.8))}
            else:
                zones.append((a["main"], z))
            as_branch[a["branch"]] -= 1
            pending.remove(a)
    for e in net.edges.values():
        fill_arrays(e)
    for j in net.junctions.values():
        plan_junction(net, j)
    for rb in net.roundabouts.values():
        plan_roundabout(net, rb)
    # crop every edge to its ports
    for e in list(net.edges.values()):
        s0, s1 = 0.0, e.s[-1]
        for end in (0, 1):
            pt = e.port[end]
            if pt and "t" in pt:
                if end == 0:
                    s0 = pt["t"]
                else:
                    s1 = e.s[-1] - pt["t"]
        if s1 - s0 < 0.5:
            s0 = s1 = (s0 + s1) / 2
            e.dead = True
        else:
            e.dead = False
        crop(e, s0, max(s1, s0 + 0.01))
        for end in (0, 1):
            pt = e.port[end]
            if pt and pt["type"] == "attach":
                i = 0 if end == 0 else -1
                e.nr[i] = pt["normal"]
                # the inner pavement edge ends exactly on the main's edge
                off = float((pt["inner_edge"] - e.p[i]) @ e.nr[i])
                if pt["side"] > 0:
                    e.eL[i] = off
                else:
                    e.eR[i] = off
    for mid, z in zones:
        M = net.edges[mid]
        M.zones.append(z)
        apply_zone(M, z)
    # the port: both parts take their corners from the same two points
    for mid, z in zones:
        M, B = net.edges[mid], net.edges[z["branch"]]
        k = np.nonzero(np.abs(M.s - z["s_nose"]) < 1e-6)[0]
        if len(k) != 2 or B.dead:
            st["ports_open"] += 1
            continue
        narrow, wide = (k[0], k[1]) if z["s_nose"] <= z["s_end"] else (k[1], k[0])
        i = 0 if z["bend"] == 0 else -1
        B.p[i] = M.p[narrow] + M.nr[narrow] * float((B.p[i] - M.p[narrow]) @ M.nr[narrow])   # onto the main's cross-section
        B.nr[i] = M.nr[narrow]
        off = float((B.p[i] - M.p[narrow]) @ M.nr[narrow])                 # branch axis in the main's frame
        if z["side"] > 0:
            B.eL[i] = M.eR[narrow] - off
            M.eR[wide] = off + B.eR[i]
        else:
            B.eR[i] = M.eL[narrow] - off
            M.eL[wide] = off + B.eL[i]
    st["zones"] = len(zones)
    return net
