"""Top-down PNG of the planned parts (a check before any mesh exists)."""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw

from . import layout

PAVE = (92, 92, 96)
JUNC = (112, 104, 96)
RING = (96, 104, 116)
GRASS = (150, 176, 120)


def render(net, box, path, px_per_m=4.0, tint=True):
    e0, n0, e1, n1 = box
    W, H = int((e1 - e0) * px_per_m), int((n1 - n0) * px_per_m)
    img = Image.new("RGB", (W, H), GRASS)
    dr = ImageDraw.Draw(img)

    def P(q):
        return ((q[0] - e0) * px_per_m, (n1 - q[1]) * px_per_m)

    def poly(pts, fill):
        if len(pts) >= 3:
            dr.polygon([P(q) for q in pts], fill=fill)

    def line(pts, fill, w):
        if len(pts) >= 2:
            dr.line([P(q) for q in pts], fill=fill, width=max(1, int(round(w * px_per_m))))

    for j in net.junctions.values():
        if "poly" in j:
            poly(j["poly"], JUNC if tint else PAVE)
    for rb in net.roundabouts.values():
        pg = rb.get("pave")
        if pg is None:
            continue
        for g in getattr(pg, "geoms", [pg]):
            poly(list(g.exterior.coords), RING if tint else PAVE)
            for h in g.interiors:
                poly(list(h.coords), (120, 160, 100))
    for e in net.edges.values():
        if e.dead:
            continue
        L, R = layout.edge_xy(e, e.eL), layout.edge_xy(e, e.eR)
        col = PAVE
        if tint and e.zones:
            col = (84, 84, 100)
        for i in range(len(e.p) - 1):
            if e.s[i + 1] - e.s[i] < 1e-6:
                continue
            c = col
            if e.tunnel[i] and e.tunnel[i + 1]:
                c = (130, 140, 120)
            elif tint and e.bridge[i] and e.bridge[i + 1]:
                c = (70, 70, 74)
            poly([L[i], L[i + 1], R[i + 1], R[i]], c)
    for e in net.edges.values():
        if e.dead:
            continue
        for kind, pts, dash, _z in layout.marking_lines(e):
            if dash:
                s = np.concatenate(([0.0], np.cumsum(np.hypot(*np.diff(pts, axis=0).T))))
                period = dash[0] + dash[1]
                k = 0.0
                while k < s[-1]:
                    a, b = k, min(k + dash[0], s[-1])
                    qa = [np.interp(a, s, pts[:, 0]), np.interp(a, s, pts[:, 1])]
                    qb = [np.interp(b, s, pts[:, 0]), np.interp(b, s, pts[:, 1])]
                    line([qa, qb], (235, 235, 235), 0.2)
                    k += period
            else:
                line(pts, (235, 235, 235) if kind != "gore" else (235, 235, 200), 0.2)
    img.save(path)
    return W, H


def render_tiles(T, box, path, px_per_m=10.0):
    """Top-down PNG of the baked meshes themselves (emit.Tiles): every
    upward triangle in its vertex colour, lower ones first. This is what the
    simulator draws, without terrain or lighting."""
    from . import emit
    e0, n0, e1, n1 = box
    W, H = int((e1 - e0) * px_per_m), int((n1 - n0) * px_per_m)
    img = Image.new("RGB", (W, H), (120, 150, 96))
    dr = ImageDraw.Draw(img)
    tris = []
    for buf in T.bufs.values():
        v, n, c = buf.v, buf.n, buf.c
        for k in range(0, len(buf.idx), 3):
            ia, ib, ic = buf.idx[k:k + 3]
            if n[ia][1] < 0.5:
                continue
            pts = [(emit.bwr.CONV_E - v[i][0], v[i][2] + emit.bwr.CONV_N) for i in (ia, ib, ic)]
            if max(p[0] for p in pts) < e0 or min(p[0] for p in pts) > e1 or max(p[1] for p in pts) < n0 or min(p[1] for p in pts) > n1:
                continue
            col = c[ia]
            rgb = (104, 132, 80) if col[3] == emit.K_GREEN else ((150, 150, 146) if col[3] == emit.K_CONCRETE else col[:3])
            tris.append(((v[ia][1] + v[ib][1] + v[ic][1]) / 3, pts, rgb))
    tris.sort(key=lambda t: t[0])
    for _z, pts, rgb in tris:
        dr.polygon([((p[0] - e0) * px_per_m, (n1 - p[1]) * px_per_m) for p in pts], fill=rgb)
    img.save(path)
    return W, H
