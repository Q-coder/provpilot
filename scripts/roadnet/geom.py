"""Polyline helpers in LV95 (E, N). Offsets u are metres to the RIGHT of travel."""
from __future__ import annotations

import math

import numpy as np

STEP = 5.0   # station spacing along every edge


def arclen(p):
    d = np.hypot(np.diff(p[:, 0]), np.diff(p[:, 1]))
    return np.concatenate(([0.0], np.cumsum(d)))


def dedupe(p, eps=0.05):
    p = np.asarray(p, dtype=float)
    keep = [0]
    for i in range(1, len(p)):
        if math.hypot(p[i, 0] - p[keep[-1], 0], p[i, 1] - p[keep[-1], 1]) > eps:
            keep.append(i)
    return p[keep]


def catmull(p, step=STEP):
    """Centripetal Catmull-Rom through the points, sampled about every `step`
    metres: sparse OSM curves (a loop ramp drawn with six nodes) come out round."""
    p = dedupe(p)
    n = len(p)
    if n < 3:
        return resample(p, step)
    ext = np.vstack([2 * p[0] - p[1], p, 2 * p[-1] - p[-2]])
    out = [p[0]]
    for i in range(n - 1):
        p0, p1, p2, p3 = ext[i], ext[i + 1], ext[i + 2], ext[i + 3]
        d = [max(1e-6, math.sqrt(np.linalg.norm(b - a))) for a, b in ((p0, p1), (p1, p2), (p2, p3))]
        t0, t1 = 0.0, d[0]
        t2 = t1 + d[1]
        t3 = t2 + d[2]
        k = max(1, int(math.ceil(np.linalg.norm(p2 - p1) / step)))
        for j in range(1, k + 1):
            t = t1 + (t2 - t1) * j / k
            a1 = (t1 - t) / (t1 - t0) * p0 + (t - t0) / (t1 - t0) * p1
            a2 = (t2 - t) / (t2 - t1) * p1 + (t - t1) / (t2 - t1) * p2
            a3 = (t3 - t) / (t3 - t2) * p2 + (t - t2) / (t3 - t2) * p3
            b1 = (t2 - t) / (t2 - t0) * a1 + (t - t0) / (t2 - t0) * a2
            b2 = (t3 - t) / (t3 - t1) * a2 + (t - t1) / (t3 - t1) * a3
            out.append((t2 - t) / (t2 - t1) * b1 + (t - t1) / (t2 - t1) * b2)
    return np.array(out)


def resample(p, step=STEP):
    """Equal spacing (about `step`), both ends kept."""
    p = np.asarray(p, dtype=float)
    s = arclen(p)
    L = s[-1]
    if L < 1e-6:
        return p[[0, -1]].copy()
    n = max(1, int(round(L / step)))
    t = np.linspace(0.0, L, n + 1)
    return np.column_stack([np.interp(t, s, p[:, 0]), np.interp(t, s, p[:, 1])])


def gauss_smooth(p, sigma, pin_ends=True, spacing=STEP):
    """Gaussian smoothing of an evenly sampled polyline. With pinned ends the
    line is smoothed as a deviation from a straight chord between the ends,
    reflected at both ends, so the ends stay and the end tangents stay free."""
    n = len(p)
    if n < 4 or sigma <= 0.0:
        return p.copy()
    r = int(math.ceil(3.0 * sigma / spacing))
    r = min(r, n - 1)
    if r < 1:
        return p.copy()
    k = np.exp(-0.5 * (np.arange(-r, r + 1) * spacing / sigma) ** 2)
    k /= k.sum()
    out = np.empty_like(p)
    for c in range(2):
        v = p[:, c]
        left = 2 * v[0] - v[r:0:-1]          # point reflection: keeps the end where it is
        right = 2 * v[-1] - v[-2:-r - 2:-1]
        out[:, c] = np.convolve(np.concatenate([left, v, right]), k, mode="valid")
    if pin_ends:
        out[0], out[-1] = p[0], p[-1]
    return out


def smooth1d(v, sigma, spacing=STEP):
    v = np.asarray(v, dtype=float)
    n = len(v)
    r = min(int(math.ceil(3.0 * sigma / spacing)), n - 1)
    if r < 1:
        return v.copy()
    k = np.exp(-0.5 * (np.arange(-r, r + 1) * spacing / sigma) ** 2)
    k /= k.sum()
    return np.convolve(np.concatenate([np.full(r, v[0]), v, np.full(r, v[-1])]), k, mode="valid")


def tangents(p):
    t = np.gradient(p, axis=0)
    l = np.hypot(t[:, 0], t[:, 1])
    l[l < 1e-9] = 1.0
    return t / l[:, None]


def rights(p):
    """Unit normals to the right of travel."""
    t = tangents(p)
    return np.column_stack([t[:, 1], -t[:, 0]])


def at(p, s, sv):
    """Point and unit tangent at arclength sv."""
    sv = min(max(sv, 0.0), s[-1])
    i = int(np.searchsorted(s, sv, side="right")) - 1
    i = min(max(i, 0), len(p) - 2)
    f = (sv - s[i]) / max(1e-9, s[i + 1] - s[i])
    q = p[i] + (p[i + 1] - p[i]) * f
    t = p[i + 1] - p[i]
    return q, t / max(1e-9, math.hypot(t[0], t[1]))


def project(p, s, q):
    """(arclength, signed offset to the right, distance) of point q on polyline p."""
    a, b = p[:-1], p[1:]
    d = b - a
    L2 = np.maximum(1e-12, (d ** 2).sum(axis=1))
    t = np.clip(((q - a) * d).sum(axis=1) / L2, 0.0, 1.0)
    c = a + d * t[:, None]
    dist = np.hypot(q[0] - c[:, 0], q[1] - c[:, 1])
    i = int(np.argmin(dist))
    cross = d[i, 0] * (q[1] - a[i, 1]) - d[i, 1] * (q[0] - a[i, 0])   # > 0: q left of travel
    return float(s[i] + t[i] * math.sqrt(L2[i])), float(-math.copysign(dist[i], cross)), float(dist[i])


def cut(p, s, s0, s1):
    """Sub-polyline between arclengths s0 < s1 (ends interpolated)."""
    s0, s1 = max(0.0, s0), min(s[-1], s1)
    if s1 - s0 < 1e-6:
        q, _ = at(p, s, s0)
        return np.array([q, q])
    m = (s > s0 + 1e-6) & (s < s1 - 1e-6)
    return np.vstack([at(p, s, s0)[0], p[m], at(p, s, s1)[0]])


def line_x(p, d, q, e):
    """Intersection of lines p + t d and q + u e: (t, u) or None when parallel."""
    den = d[0] * e[1] - d[1] * e[0]
    if abs(den) < 1e-6:
        return None
    w = q - p
    return (w[0] * e[1] - w[1] * e[0]) / den, (w[0] * d[1] - w[1] * d[0]) / den


def bezier2(a, c, b, n=8):
    t = np.linspace(0.0, 1.0, n + 1)[:, None]
    return (1 - t) ** 2 * a + 2 * (1 - t) * t * c + t ** 2 * b


def bezier3(a, c0, c1, b, n=10):
    t = np.linspace(0.0, 1.0, n + 1)[:, None]
    return (1 - t) ** 3 * a + 3 * (1 - t) ** 2 * t * c0 + 3 * (1 - t) * t ** 2 * c1 + t ** 3 * b


def fit_circle(p):
    """Least-squares circle: (centre, radius, rms residual)."""
    x, y = p[:, 0] - p[:, 0].mean(), p[:, 1] - p[:, 1].mean()
    A = np.column_stack([2 * x, 2 * y, np.ones(len(x))])
    sol, *_ = np.linalg.lstsq(A, x * x + y * y, rcond=None)
    cx, cy = sol[0], sol[1]
    r = math.sqrt(max(1e-9, sol[2] + cx * cx + cy * cy))
    res = np.hypot(x - cx, y - cy) - r
    return np.array([cx + p[:, 0].mean(), cy + p[:, 1].mean()]), r, float(np.sqrt((res ** 2).mean()))
