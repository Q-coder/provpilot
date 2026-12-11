"""Rail kit core: dimensions, track drawing, catenary, tunnels, bridges.

Pure Python on top of the road kit core (scripts/road_kit/kit.py: `Plan`,
`Sink`), shared by

  generate_railkit.py   builds the kit elements in Blender (RailKit_EU.blend,
                        glb/*.glb): the catalogue, to look at and to check
  scripts/railnet       builds the railways of the scenery from OSM tracks
                        with the same drawing code (docs/RAIL_KIT.md)

How a track is made
  Like a road surface, a railway is drawn as a *plan*: polygons in painter's
  order, each with a material and a height, overlaid into ONE surface layer.
  A track is a ballast bed, a sleeper band and two rails (regions 0.172 m
  high: the walls are generated). Tracks are drawn along a `Path`; where
  paths run into each other (a turnout, a crossing, a double slip) the
  overlay joins their rails, sleepers and beds by itself: blades and frogs
  are the union of the two routes' rails. Nothing is stacked.

Heights are metres above the SLEEPER TOP (z = 0); the rail top is RAIL_H.
Everything outside the plan (ballast shoulders, catenary, tunnel lining,
portal, arches, truss, props) is drawn into the same `Sink`.
"""
import bisect
import math
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROAD = os.path.normpath(os.path.join(_HERE, '..', 'road_kit'))
if _ROAD not in sys.path:
    sys.path.insert(0, _ROAD)
import kit                                   # noqa: E402
from kit import Plan, Sink, arc_n, _face_to  # noqa: E402,F401

# ---------------- dimensions (metres, Swiss standard gauge practice) ----------------
GAUGE = 1.435
RAIL_HEAD = 0.072            # rail head width (UIC 60)
RAIL_H = 0.172               # rail top above the sleeper top
RAIL_U = (GAUGE + RAIL_HEAD) / 2.0   # rail centre from the track axis
SLEEPER_L, SLEEPER_W, SLEEPER_PITCH = 2.6, 0.26, 0.6
BED_HALF = 1.9               # ballast crown: half the track spacing, so that neighbouring beds are one
SHOULDER_OUT, SHOULDER_DOWN = 0.75, 0.5      # ballast slope 1 : 1.5
TRACK_SPACING = 3.8          # track centres on the open line
STRAIGHT_L = 50.0
# turnouts: (radius, 1 : n)
EW_300, EW_185, EW_500 = (300.0, 9.0), (185.0, 9.0), (500.0, 12.0)
# catenary (SBB R-FL style): heights above the sleeper top
WIRE_Z = RAIL_H + 5.3        # contact wire
SYS_H = 1.4                  # messenger above the contact wire at a support
SYS_H_TUNNEL = 0.45
WIRE_SAG = 0.9               # messenger sag at mid-span
MAST_OFF = 3.0               # mast centre from the track axis
MAST_Z = 8.4                 # mast top
MAST_SPAN = 50.0
STAGGER = 0.2                # contact wire zig-zag at the supports
WIRE_R = 0.014
# platforms (P55: 0.55 m above the rail top, edge 1.65 m from the axis)
PLAT_Z = RAIL_H + 0.55
PLAT_EDGE = 1.65
PLAT_SIDE_W, PLAT_ISLAND_W = 4.0, 8.0
PLAT_STONE = 0.35            # edge stones
PLAT_LINE_IN, PLAT_LINE_W = 0.75, 0.10       # white safety line
CANOPY_Z = PLAT_Z + 4.4      # underside of a platform roof
CANOPY_T = 0.22
# tunnel: walls TUN_HALF beside the outer track axes, one vault from wall to wall
TUN_HALF = 2.9
TUN_WALL_H = 3.6             # springing above the sleeper top
TUN_RISE = 2.9               # crown = 6.5
TUN_SHELL = 0.6
TUN_WING, TUN_HEAD, TUN_PORTAL_T = 2.5, 1.4, 0.8
VAULT_U = sorted({round(sg * TUN_HALF * math.cos(math.radians(a)), 4)
                  for a in range(0, 91, 15) for sg in (1, -1)})
SHELL_U = sorted({round(sg * (TUN_HALF + TUN_SHELL) * math.cos(math.radians(a)), 4)
                  for a in range(0, 91, 15) for sg in (1, -1)})
# bridges
DECK_BED = 1.9               # ballast trough half width
DECK_KERB, DECK_KERB_Z = 0.5, 0.35           # walkway / cable duct
DECK_PARAPET, DECK_PARAPET_Z = 0.25, 1.25
DECK_HALF = DECK_BED + DECK_KERB + DECK_PARAPET
DECK_DEPTH = 1.3             # girder deck
ARCH_DECK = 0.5              # masonry viaduct: fill over the arch crown
ARCH_SPAN, ARCH_PIER = 16.0, 2.2
ARCH_CLEAR = 5.6             # springing over the ground of an arch that spans tracks
TRUSS_H, TRUSS_PANEL = 7.6, 6.25
DECK_Z = 8.0                 # bridge elements of the kit stand this high

MAT_DEFS = dict(kit.MAT_DEFS)
MAT_DEFS.update({
    'Ballast':      ((0.115, 0.105, 0.095, 1), 0.98, 0.0),
    'SleeperBand':  ((0.115, 0.105, 0.095, 1), 0.98, 0.0),   # the bake: sleepers drawn by the shader
    'Sleeper':      ((0.34, 0.33, 0.31, 1), 0.90, 0.0),
    'Rail':         ((0.42, 0.42, 0.44, 1), 0.30, 0.9),
    'RailSide':     ((0.13, 0.075, 0.045, 1), 0.85, 0.3),
    'Platform':     ((0.16, 0.16, 0.17, 1), 0.90, 0.0),
    'PlatformEdge': ((0.50, 0.50, 0.48, 1), 0.85, 0.0),
    'Wire':         ((0.10, 0.085, 0.07, 1), 0.50, 0.8),
    'Insulator':    ((0.30, 0.16, 0.08, 1), 0.40, 0.0),
    'Roof':         ((0.46, 0.48, 0.50, 1), 0.55, 0.4),
    'Glass':        ((0.20, 0.28, 0.33, 1), 0.15, 0.2),
    'Wall':         ((0.72, 0.68, 0.58, 1), 0.90, 0.0),
    'WallBase':     ((0.42, 0.40, 0.37, 1), 0.90, 0.0),
    'RoofTile':     ((0.30, 0.11, 0.07, 1), 0.80, 0.0),
    'Door':         ((0.16, 0.10, 0.06, 1), 0.70, 0.0),
    'Stone':        ((0.36, 0.34, 0.31, 1), 0.95, 0.0),
    'Steel':        ((0.20, 0.27, 0.26, 1), 0.55, 0.6),
    'TunnelFloor':  ((0.25, 0.25, 0.24, 1), 0.95, 0.0),
    'Earth':        ((0.10, 0.22, 0.07, 1), 0.95, 0.0),
    'BufferRed':    ((0.65, 0.05, 0.04, 1), 0.60, 0.0),
    'LightWhite':   ((1.00, 1.00, 0.95, 1), 0.30, 0.0),
})
EMISSIVE = set(kit.EMISSIVE) | {'LightWhite'}


def side_mat(pts, mat):
    """A rail's flanks are rusty: 'Rail' on a face that is not level."""
    if mat != 'Rail':
        return mat
    ax, ay, az = (pts[1][i] - pts[0][i] for i in range(3))
    bx, by, bz = (pts[-1][i] - pts[0][i] for i in range(3))
    n = (ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx)
    l = math.sqrt(n[0] * n[0] + n[1] * n[1] + n[2] * n[2])
    return mat if l < 1e-12 or abs(n[2]) / l > 0.7 else 'RailSide'


# ---------------- paths ----------------
def _left(h):
    return (-math.sin(h), math.cos(h))


class Path:
    """A track axis: dense 2D polyline with unit LEFT normals.
    (s, u) = (arclength, metres left of the axis)."""

    def __init__(self, pts, normals=None):
        self.p = [(float(p[0]), float(p[1])) for p in pts]
        n = len(self.p)
        self.cum = [0.0]
        for a, b in zip(self.p, self.p[1:]):
            self.cum.append(self.cum[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
        self.length = self.cum[-1]
        if normals is None:
            normals = []
            for i in range(n):
                a, b = self.p[max(i - 1, 0)], self.p[min(i + 1, n - 1)]
                l = math.hypot(b[0] - a[0], b[1] - a[1]) or 1.0
                normals.append((-(b[1] - a[1]) / l, (b[0] - a[0]) / l))
        self.n = [(float(a), float(b)) for a, b in normals]

    @classmethod
    def straight(cls, a, b):
        return cls([a, b])

    def at(self, s):
        """(x, y, nx, ny) at arclength s (clamped)."""
        s = max(0.0, min(s, self.length))
        i = max(1, min(bisect.bisect_left(self.cum, s), len(self.p) - 1))
        f = (s - self.cum[i - 1]) / max(1e-9, self.cum[i] - self.cum[i - 1])
        a, b = self.p[i - 1], self.p[i]
        na, nb = self.n[i - 1], self.n[i]
        nx, ny = na[0] + (nb[0] - na[0]) * f, na[1] + (nb[1] - na[1]) * f
        l = math.hypot(nx, ny) or 1.0
        return a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, nx / l, ny / l

    def pt(self, s, u=0.0):
        x, y, nx, ny = self.at(s)
        return (x + nx * u, y + ny * u)

    def heading(self, s):
        """Degrees, counter-clockwise from +X."""
        _x, _y, nx, ny = self.at(s)
        return math.degrees(math.atan2(-nx, ny))

    def stations(self, s0, s1, step=None):
        """s0, the path's own points between, s1 (and every `step` at most)."""
        s0, s1 = max(0.0, s0), min(self.length, s1)
        out = [s0] + [c for c in self.cum if s0 + 1e-6 < c < s1 - 1e-6] + [s1]
        if step:
            fine = [out[0]]
            for a, b in zip(out, out[1:]):
                k = max(1, int(math.ceil((b - a) / step - 1e-9)))
                fine += [a + (b - a) * j / k for j in range(1, k + 1)]
            out = fine
        return out

    def project(self, q):
        """(s, u, distance) of the point q."""
        best = (0.0, 0.0, float('inf'))
        for i in range(len(self.p) - 1):
            a, b = self.p[i], self.p[i + 1]
            dx, dy = b[0] - a[0], b[1] - a[1]
            l2 = dx * dx + dy * dy
            if l2 < 1e-12:
                continue
            t = max(0.0, min(1.0, ((q[0] - a[0]) * dx + (q[1] - a[1]) * dy) / l2))
            cx, cy = a[0] + dx * t, a[1] + dy * t
            d = math.hypot(q[0] - cx, q[1] - cy)
            if d < best[2]:
                cr = dx * (q[1] - a[1]) - dy * (q[0] - a[0])
                best = (self.cum[i] + t * math.sqrt(l2), math.copysign(d, cr), d)
        return best


class Trace:
    """Pen that draws a path from straights and arcs."""

    def __init__(self, p=(0.0, 0.0), heading=0.0):
        self.h = math.radians(heading)
        self.pts = [(float(p[0]), float(p[1]))]
        self.nrm = [_left(self.h)]

    def line(self, length):
        if length > 1e-6:
            x, y = self.pts[-1]
            self.pts.append((x + length * math.cos(self.h), y + length * math.sin(self.h)))
            self.nrm.append(_left(self.h))
        return self

    def arc(self, radius, sweep_deg):
        """Positive sweep turns left."""
        sw = math.radians(sweep_deg)
        if abs(sw) < 1e-9:
            return self
        sg = 1.0 if sw > 0 else -1.0
        x0, y0 = self.pts[-1]
        n0 = _left(self.h)
        k = arc_n(radius, abs(sweep_deg))
        for i in range(1, k + 1):
            n1 = _left(self.h + sw * i / k)
            self.pts.append((x0 + sg * radius * (n0[0] - n1[0]), y0 + sg * radius * (n0[1] - n1[1])))
            self.nrm.append(n1)
        self.h += sw
        return self

    def path(self):
        return Path(self.pts, self.nrm)


def path_port(name, path, s, section, out=True, z=0.0):
    x, y = path.pt(s)
    hd = path.heading(s)
    return kit.port(name, (x, y, z), hd if out else hd + 180.0, section)


def path_xf(path, zs=None, z0=0.0):
    """Transform (s, u, z) -> (x, y, z) along a path; zs = height per path
    point (else level at z0)."""
    def xf(s, u, z):
        x, y, nx, ny = path.at(s)
        if zs is None:
            h = z0
        else:
            sc = max(0.0, min(s, path.length))
            i = max(1, min(bisect.bisect_left(path.cum, sc), len(path.p) - 1))
            f = (sc - path.cum[i - 1]) / max(1e-9, path.cum[i] - path.cum[i - 1])
            h = zs[i - 1] + (zs[i] - zs[i - 1]) * f
        return (x + nx * u, y + ny * u, h + z)
    return xf


# ---------------- drawing a track into a plan ----------------
def strip(plan, path, s0, s1, u0, u1, mat, z=0.0, step=None):
    ss = path.stations(s0, s1, step)
    for a, b in zip(ss, ss[1:]):
        plan.poly([path.pt(a, u0), path.pt(b, u0), path.pt(b, u1), path.pt(a, u1)], mat, z)


def lay_bed(plan, path, s0, s1, half=BED_HALF, mat='Ballast', z=0.0):
    strip(plan, path, s0, s1, -half, half, mat, z)


def lay_sleepers(plan, path, s0, s1, mode='real'):
    """mode 'real': one polygon per sleeper (the kit elements); 'band': one
    band the bake's shader draws the sleepers into."""
    if mode == 'band':
        strip(plan, path, s0, s1, -SLEEPER_L / 2, SLEEPER_L / 2, 'SleeperBand')
    elif mode == 'real':
        n = max(1, int(round((s1 - s0) / SLEEPER_PITCH)))
        pitch = (s1 - s0) / n
        h, l = SLEEPER_W / 2, SLEEPER_L / 2
        for k in range(n):
            c = s0 + (k + 0.5) * pitch
            plan.poly([path.pt(c - h, -l), path.pt(c + h, -l), path.pt(c + h, l), path.pt(c - h, l)], 'Sleeper')


def lay_rails(plan, path, s0, s1):
    for sg in (1.0, -1.0):
        strip(plan, path, s0, s1, sg * RAIL_U - RAIL_HEAD / 2, sg * RAIL_U + RAIL_HEAD / 2, 'Rail', RAIL_H)


def lay_tracks(plan, runs, sleepers='real', bed='Ballast', bed_half=BED_HALF):
    """runs = [(path, s0, s1)]: all beds, then all sleepers, then all rails,
    so that tracks running into each other join."""
    if bed:
        for p, a, b in runs:
            lay_bed(plan, p, a, b, bed_half, bed)
    for p, a, b in runs:
        lay_sleepers(plan, p, a, b, sleepers)
    for p, a, b in runs:
        lay_rails(plan, p, a, b)


def lay_port(plan, path, s, half=BED_HALF + 12.0):
    plan.port(path.pt(s, -half), path.pt(s, half))


def lay_turnout_sleepers(plan, main, divs, s0, s1, reach=2.0):
    """Sleepers of `main` from s0 to s1; where another path of `divs` runs
    within `reach` beside it they are the turnout's long bearers: square to
    the main track, out to the other track's far sleeper end."""
    n = max(1, int(round((s1 - s0) / SLEEPER_PITCH)))
    pitch = (s1 - s0) / n
    h, l = SLEEPER_W / 2, SLEEPER_L / 2
    for k in range(n):
        c = s0 + (k + 0.5) * pitch
        lo, hi = -l, l
        q = main.pt(c)
        for dv in divs:
            sd, ud, d = dv.project(q)
            if d <= reach and 1e-3 < sd < dv.length - 1e-3:
                lo, hi = min(lo, -ud - l), max(hi, -ud + l)
        plan.poly([main.pt(c - h, lo), main.pt(c + h, lo), main.pt(c + h, hi), main.pt(c - h, hi)], 'Sleeper')


def offset_path(path, u):
    """The path u metres to the left."""
    return Path([path.pt(c, u) for c in path.cum], path.n)


def turnout_paths(radius=300.0, n=9.0, hand=1, lead=0.0, length=None):
    """Simple turnout: (main path, diverging path, angle deg, standard
    length 2 t). hand +1 = left. The diverging route is an arc of `radius`
    through atan(1/n), then straight."""
    a = math.atan(1.0 / n)
    t = radius * math.tan(a / 2.0)
    L = length or (lead + 2.0 * t)
    main = Path.straight((0.0, 0.0), (L, 0.0))
    tr = Trace().line(lead).arc(radius, hand * math.degrees(a))
    tr.line(max(0.0, (L - lead - radius * math.sin(a)) / math.cos(a)))
    return main, tr.path(), math.degrees(a), lead + 2.0 * t


def frog_s(radius):
    """Station on the main track where the inner rails of a turnout cross."""
    return radius * math.sin(math.sqrt(2.0 * 2.0 * RAIL_U / radius))


def lay_check_rails(plan, path, s, side, half=2.2):
    """Check rail inside the rail on `side` (+1 left), about station s."""
    u = side * (RAIL_U - RAIL_HEAD / 2 - 0.045)
    strip(plan, path, s - half, s + half, u - side * RAIL_HEAD * 0.8, u, 'Rail', RAIL_H)


def shoulders(mb, plan, xf=None, out=SHOULDER_OUT, down=SHOULDER_DOWN, outdir=None, mat='Ballast', wall_mat='PlatformEdge',
              bank=None, room=None, keep=None):
    """After plan.build: the ballast slope along the plan's outer boundary
    (where it is at z = 0) and a wall under a boundary that is higher (the
    back of a platform). outdir(P) -> unit vector out of the plan at P
    (else from the boundary itself). bank = (out, down, material): a second
    slope beyond the ballast foot, into the terrain. room(P) -> metres the
    slopes may go out at P (None: all). keep(P, Q) -> False leaves a
    boundary segment alone (a tunnel's floor ends at its wall)."""
    xf = xf or (lambda x, y, z: (x, y, z))
    acc, segs = {}, []
    for P, Q, z in plan.boundary:
        dx, dy = Q[0] - P[0], Q[1] - P[1]
        l = math.hypot(dx, dy)
        if l < 1e-6 or (keep is not None and not keep(P, Q)):
            continue
        if z > 0.02:
            mb.wall(xf(P[0], P[1], z), xf(P[0], P[1], -down), xf(Q[0], Q[1], -down), xf(Q[0], Q[1], z), wall_mat, 0.0, l)
            z = -down                       # the bank starts under the wall
            if bank is None:
                continue
            flat = True
        else:
            flat = False
        n = (dy / l, -dx / l)               # outside is on the right of P -> Q
        for K in (P, Q):
            k = (round(K[0], 4), round(K[1], 4))
            a = acc.setdefault(k, [0.0, 0.0])
            a[0] += n[0]
            a[1] += n[1]
        segs.append((P, Q, n, flat, z))
    stages = [] if bank is None else [(bank[0], bank[1], bank[2])]
    for P, Q, n, flat, z in segs:
        rows = []
        for K in (P, Q):
            if outdir is not None:
                d = outdir(K)
            else:
                a = acc[(round(K[0], 4), round(K[1], 4))]
                l = math.hypot(a[0], a[1])
                d = (a[0] / l, a[1] / l) if l > 0.3 else n
            if d[0] * n[0] + d[1] * n[1] < 0.2:
                d = n
            r = 1.0 if room is None else max(0.0, min(1.0, room(K)))
            row = [(K[0], K[1], z)]
            reach, drop = 0.0, -z
            if not flat:
                reach, drop = out * r, down * r
                row.append((K[0] + d[0] * reach, K[1] + d[1] * reach, -drop))
            for bo, bd, _bm in stages:
                reach, drop = reach + bo * r, drop + bd * r
                row.append((K[0] + d[0] * reach, K[1] + d[1] * reach, -drop))
            rows.append(row)
        mats = ([] if flat else [mat]) + [s[2] for s in stages]
        for k, m in enumerate(mats):
            a0, a1, b0, b1 = rows[0][k], rows[0][k + 1], rows[1][k], rows[1][k + 1]
            if math.dist(a0, a1) < 1e-4 and math.dist(b0, b1) < 1e-4:
                continue
            mb.face([xf(*a0), xf(*a1), xf(*b1), xf(*b0)], m, [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)])


# ---------------- platforms ----------------
def lay_platform(plan, path, s0, s1, u_edge, u_back, line=True, stone=True):
    """Platform between the offsets u_edge (the edge at a track) and u_back
    (the back, or a second edge when `both`)."""
    sg = 1.0 if u_back > u_edge else -1.0
    strip(plan, path, s0, s1, u_edge, u_back, 'Platform', PLAT_Z)
    if stone:
        strip(plan, path, s0, s1, u_edge, u_edge + sg * PLAT_STONE, 'PlatformEdge', PLAT_Z)
    if line:
        strip(plan, path, s0, s1, u_edge + sg * PLAT_LINE_IN, u_edge + sg * (PLAT_LINE_IN + PLAT_LINE_W), 'MarkWhite', PLAT_Z)


def slab(mb, poly, z_top, thick, mat, soffit=None):
    """Level slab over a 2D polygon (a platform roof)."""
    pl = Plan(xf=lambda x, y, z: (x, y, z_top + z), skirt=thick, skirt_mat=mat, soffit=soffit or mat)
    pl.poly(poly, mat)
    pl.build(mb)


def canopy(mb, path, s0, s1, u0, u1, z_base=0.0, col_every=10.0, xf=None):
    """Platform roof over (s0..s1, u0..u1): slab on a row of columns."""
    xf = xf or (lambda x, y, z: (x, y, z + z_base))
    pl = Plan(xf=lambda s, u, z: xf(*path.pt(s, u), CANOPY_Z + CANOPY_T + z), skirt=CANOPY_T, skirt_mat='Roof', soffit='Roof')
    ss = path.stations(s0, s1)
    for a, b in zip(ss, ss[1:]):
        pl.poly([(a, u0), (b, u0), (b, u1), (a, u1)], 'Roof')
    pl.build(mb)
    um = (u0 + u1) / 2.0
    n = max(1, int(round((s1 - s0 - 2.0) / col_every)))
    for k in range(n + 1):
        s = s0 + 1.0 + (s1 - s0 - 2.0) * k / n
        x, y = path.pt(s, um)
        b, t = xf(x, y, PLAT_Z), xf(x, y, CANOPY_Z + 0.02)
        column(mb, b, t[2], 0.12, 'MetalDark')


# ---------------- small solid parts ----------------
def beam(mb, a, b, w, mat, h=None, caps=False):
    """Member of rectangular section (w across, h up) from a to b."""
    h = w if h is None else h
    d = [b[i] - a[i] for i in range(3)]
    L = math.sqrt(sum(c * c for c in d))
    if L < 1e-6:
        return
    ex = [c / L for c in d]
    up = (0.0, 0.0, 1.0) if abs(ex[2]) < 0.95 else (1.0, 0.0, 0.0)
    ey = [up[1] * ex[2] - up[2] * ex[1], up[2] * ex[0] - up[0] * ex[2], up[0] * ex[1] - up[1] * ex[0]]
    l = math.sqrt(sum(c * c for c in ey))
    ey = [c / l for c in ey]
    ez = [ex[1] * ey[2] - ex[2] * ey[1], ex[2] * ey[0] - ex[0] * ey[2], ex[0] * ey[1] - ex[1] * ey[0]]
    cs = [(-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)]
    ra = [tuple(a[i] + ey[i] * u + ez[i] * v for i in range(3)) for u, v in cs]
    rb = [tuple(b[i] + ey[i] * u + ez[i] * v for i in range(3)) for u, v in cs]
    mid = tuple((a[i] + b[i]) / 2 for i in range(3))
    for k in range(4):
        k2 = (k + 1) % 4
        _face_to(mb, [ra[k], ra[k2], rb[k2], rb[k]], mat, mid, toward=False)
    if caps:
        _face_to(mb, ra, mat, mid, toward=False)
        _face_to(mb, rb, mat, mid, toward=False)


def column(mb, base, z_top, r, mat, segs=6):
    mb.cyl(base[0], base[1], base[2], z_top, r, mat, segs=segs, top=True)


def block(mb, c, d, half_l, half_w, z0, z1, mat, bottom=False, top=True):
    """Box about c = (x, y), long side along the unit vector d."""
    n = (-d[1], d[0])
    pts = [(c[0] + d[0] * a + n[0] * b, c[1] + d[1] * a + n[1] * b)
           for a, b in ((-half_l, -half_w), (half_l, -half_w), (half_l, half_w), (-half_l, half_w))]
    mb.prism(pts, z0, z1, mat, top=top, bottom=bottom)


class Local(Sink):
    """Sink in a local frame: x along `d`, y to its left, z up from `o`."""

    def __init__(self, mb, o, d):
        self.mb, self.o = mb, o
        l = math.hypot(d[0], d[1]) or 1.0
        self.d = (d[0] / l, d[1] / l)

    def w(self, p):
        return (self.o[0] + self.d[0] * p[0] - self.d[1] * p[1],
                self.o[1] + self.d[1] * p[0] + self.d[0] * p[1],
                self.o[2] + (p[2] if len(p) > 2 else 0.0))

    def face(self, pts, mat, uvs=None):
        self.mb.face([self.w(p) for p in pts], mat, uvs)


# ---------------- catenary ----------------
def mast(mb, base, to_track, reach=MAST_OFF, sys_h=SYS_H, stagger=0.0, top=MAST_Z, foot=True):
    """Mast with a cantilever: base (x, y, z of the sleeper top), `to_track`
    the unit vector from the mast to the track axis `reach` metres away.
    The contact wire is held at reach + stagger."""
    L = Local(mb, base, to_track)
    if foot:
        L.box(-0.35, 0.35, -0.35, 0.35, -0.6, 0.15, 'ConcreteDark')
    L.box(-0.11, 0.11, -0.09, 0.09, 0.15, top, 'Metal')
    xw = reach + stagger
    zw, zm = WIRE_Z, WIRE_Z + sys_h
    beam(mb, L.w((0.55, 0, zm + 0.25)), L.w((xw + 0.25, 0, zm + 0.05)), 0.07, 'Metal')          # top tube
    beam(mb, L.w((0.55, 0, zw + 0.57)), L.w((xw * 0.82, 0, zm + 0.08)), 0.07, 'Metal')          # strut
    beam(mb, L.w((xw * 0.45, 0, zw + 0.42 + (zm - zw - 0.34) * 0.55)), L.w((xw - 1.1 if xw > 2.2 else xw + 1.1, 0, zw + 0.32)), 0.04, 'Metal')
    beam(mb, L.w((xw - 1.1 if xw > 2.2 else xw + 1.1, 0, zw + 0.32)), L.w((xw, 0, zw + 0.03)), 0.03, 'Metal')    # steady arm
    for z in (zm + 0.25, zw + 0.45):
        beam(mb, L.w((0.11, 0, z)), L.w((0.55, 0, z + (0.0 if z > zm else 0.12))), 0.12, 'Insulator')
    return L.w((xw, 0.0, 0.0))


def portal(mb, a, b, tracks=(), sys_h=SYS_H, top=MAST_Z + 0.6):
    """Gantry: masts at a and b (x, y, z), a lattice beam between them and a
    drop post over every track point in `tracks`."""
    d = (b[0] - a[0], b[1] - a[1])
    l = math.hypot(*d) or 1.0
    d = (d[0] / l, d[1] / l)
    for p in (a, b):
        L = Local(mb, p, d)
        L.box(-0.4, 0.4, -0.4, 0.4, -0.6, 0.15, 'ConcreteDark')
        L.box(-0.13, 0.13, -0.11, 0.11, 0.15, top, 'Metal')
    za, zb = a[2] + top, b[2] + top
    for dz in (-0.15, -0.75):
        beam(mb, (a[0], a[1], za + dz), (b[0], b[1], zb + dz), 0.10, 'Metal')
    k = max(2, int(round(l / 1.6)))
    for i in range(k):
        f0, f1 = i / k, (i + 1) / k
        p0 = (a[0] + d[0] * l * f0, a[1] + d[1] * l * f0, za + (zb - za) * f0 - (0.15 if i % 2 else 0.75))
        p1 = (a[0] + d[0] * l * f1, a[1] + d[1] * l * f1, za + (zb - za) * f1 - (0.75 if i % 2 else 0.15))
        beam(mb, p0, p1, 0.05, 'Metal')
    for t in tracks:
        zt = t[2] + WIRE_Z
        f = max(0.0, min(1.0, ((t[0] - a[0]) * d[0] + (t[1] - a[1]) * d[1]) / l))
        zb_ = za + (zb - za) * f - 0.75
        beam(mb, (t[0], t[1], zb_), (t[0], t[1], zt + sys_h - 0.1), 0.07, 'Metal')
        beam(mb, (t[0], t[1], zt + sys_h - 0.1), (t[0], t[1], zt + sys_h + 0.05), 0.13, 'Insulator', caps=True)
        beam(mb, (t[0] - d[0] * 0.9, t[1] - d[1] * 0.9, zt + 0.3), (t[0], t[1], zt + 0.03), 0.03, 'Metal')
        beam(mb, (t[0] - d[0] * 0.9, t[1] - d[1] * 0.9, zt + 0.3), (t[0], t[1], zt + sys_h - 0.1), 0.04, 'Metal')


def wires(mb, a, b, sys_h=SYS_H, sag=WIRE_SAG, droppers=3, r=WIRE_R):
    """One span of catenary between the support points a and b (x, y, z of
    the sleeper top under the wire): contact wire, messenger, droppers."""
    L = math.dist(a, b)
    if L < 0.5:
        return
    sag = min(sag, sys_h - 0.25) * min(1.0, (L / MAST_SPAN) ** 2)

    def at(t, up):
        return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t + up)

    beam(mb, at(0.0, WIRE_Z), at(1.0, WIRE_Z), 2 * r, 'Wire')
    n = droppers + 1
    prev = at(0.0, WIRE_Z + sys_h)
    for k in range(1, n + 1):
        t = k / n
        cur = at(t, WIRE_Z + sys_h - 4.0 * sag * t * (1.0 - t))
        beam(mb, prev, cur, 2 * r, 'Wire')
        if k < n:
            beam(mb, at(t, WIRE_Z), cur, r, 'Wire')
        prev = cur


def catenary(mb, path, s0, s1, zf=None, side=1, span=MAST_SPAN, masts=True, sys_h=SYS_H, reach=MAST_OFF, foot=True):
    """Masts (on `side`, +1 = left) and wires along a path from s0 to s1.
    zf(s) = sleeper top height. A mast stands half a span from an end that
    is a port, so elements in a row give an even spacing."""
    zf = zf or (lambda s: 0.0)
    n = max(1, int(round((s1 - s0) / span)))
    sup = [s0 + (s1 - s0) * (k + 0.5) / n for k in range(n)]
    pts = []
    for k, s in enumerate(sup):
        stg = STAGGER if k % 2 == 0 else -STAGGER
        x, y, nx, ny = path.at(s)
        if masts:
            base = (x + nx * side * reach, y + ny * side * reach, zf(s))
            pts.append(mast(mb, base, (-nx * side, -ny * side), reach, sys_h, stg * side * -1.0, foot=foot))
        else:
            pts.append((x + nx * stg, y + ny * stg, zf(s)))
    seq = [(*path.pt(s0), zf(s0))] + pts + [(*path.pt(s1), zf(s1))]
    for a, b in zip(seq, seq[1:]):
        half = (a is seq[0]) or (b is seq[-1])
        wires(mb, a, b, sys_h, WIRE_SAG, droppers=1 if half else 3)


# ---------------- tunnel ----------------
def vault_z(dw):
    """Lining height over the sleeper top at dw metres from the wall: a
    quarter ellipse over the first TUN_HALF, level beyond (the crown of a
    double track tunnel, the ceiling of a hall)."""
    if dw >= TUN_HALF:
        return TUN_WALL_H + TUN_RISE
    return TUN_WALL_H + TUN_RISE * math.sqrt(max(0.0, 1.0 - (1.0 - max(0.0, dw) / TUN_HALF) ** 2))


def shell_z(dw):
    """Outside of the lining; dw as for vault_z (the shell's own wall is
    TUN_SHELL further out)."""
    a = TUN_HALF + TUN_SHELL
    d = dw + TUN_SHELL
    if d >= a:
        return TUN_WALL_H + TUN_RISE + TUN_SHELL
    return TUN_WALL_H + (TUN_RISE + TUN_SHELL) * math.sqrt(max(0.0, 1.0 - (1.0 - max(0.0, d) / a) ** 2))


def wall_dist_parallel(offsets):
    """dw(x, y) for straight tracks along X at the offsets y."""
    us = sorted(offsets)
    groups = [[us[0], us[0]]]
    for u in us[1:]:
        if u - groups[-1][1] <= 2 * TUN_HALF:
            groups[-1][1] = u
        else:
            groups.append([u, u])

    def dw(x, y):
        return max(min(y - (lo - TUN_HALF), (hi + TUN_HALF) - y) for lo, hi in groups)
    return dw


class Flip(Sink):
    """Faces reversed (a ceiling is a plan seen from below)."""

    def __init__(self, mb):
        self.mb = mb

    def face(self, pts, mat, uvs=None):
        self.mb.face(list(reversed(pts)), mat, list(reversed(uvs)) if uvs else None)


def lay_vault(plan, path, s0, s1, us=VAULT_U, mat='TunnelVault'):
    for a, b in zip(us, us[1:]):
        strip(plan, path, s0, s1, a, b, mat)


def tunnel_lining(mb, runs, dist, base, ports=(), shell=False, walls=True, floor_z=0.0):
    """Lining over the track runs [(path, s0, s1)]: vault (a plan seen from
    below, lifted by vault_z of dist(x, y) = distance to the wall),
    walls along its boundary and optionally the outer shell.
    base(x, y) = sleeper top height. ports = [(a, b)] open boundary lines.
    Returns the vault's plan (its boundary = the walls' line)."""
    pl = Plan(xf=lambda x, y, z: (x, y, base(x, y) + vault_z(dist(x, y))), skirt=0.0)
    for p, a, b in runs:
        lay_vault(pl, p, a, b)
    for a, b in ports:
        pl.port(a, b)
    pl.build(Flip(mb))
    if walls:
        for P, Q, _z in pl.boundary:
            hp, hq = base(*P), base(*Q)
            mb.wall((Q[0], Q[1], hq + TUN_WALL_H), (Q[0], Q[1], hq + floor_z), (P[0], P[1], hp + floor_z), (P[0], P[1], hp + TUN_WALL_H),
                    'TunnelWall', 0.0, math.dist(P, Q))
    if shell:
        def sxf(x, y, z):
            return (x, y, base(x, y) + (z if z < -0.01 else shell_z(dist(x, y))))
        ps = Plan(xf=sxf, skirt=1.0, skirt_mat='Concrete')
        for p, a, b in runs:
            lay_vault(ps, p, a, b, SHELL_U, 'Concrete')
        for a, b in ports:
            ps.port(a, b)
        ps.build(mb)
    return pl


def portal_wall(mb, p, across, fwd, us, base_z, wing=TUN_WING, head=TUN_HEAD, mat='Concrete', foot=-1.0, top_fn=None, wings=None):
    """Portal wall across a tunnel mouth: p = (x, y) on the mouth line,
    `across` the unit vector along it (u grows with it), `fwd` the unit
    vector out of the tunnel, us = offsets of the track axes on the line.
    The opening follows vault_z per track. top_fn(u) lifts the wall's top
    (to the terrain). wings = (towards -u, towards +u) where the two sides
    differ (a track passes beside the mouth). Returns (u_min, u_max, top)."""
    a = TUN_HALF
    brk = {round(u + v, 4) for u in us for v in VAULT_U}
    w0, w1 = wings if wings is not None else (wing, wing)
    u0, u1 = min(us) - a - w0, max(us) + a + w1
    brk |= {round(u0, 4), round(u1, 4)}
    brk = sorted(brk)
    top0 = TUN_WALL_H + TUN_RISE + TUN_SHELL + head

    def top(u):
        return max(top0, top_fn(u)) if top_fn else top0

    srt = sorted(us)
    groups = [[srt[0], srt[0]]]
    for u in srt[1:]:
        if u - groups[-1][1] <= 2 * a:
            groups[-1][1] = u
        else:
            groups.append([u, u])

    def opening(u):
        for lo, hi in groups:
            if lo - a - 1e-6 <= u <= hi + a + 1e-6:
                return vault_z(min(u - (lo - a), (hi + a) - u))
        return None

    def q(u, v, back):
        k = -TUN_PORTAL_T if back else 0.0
        return (p[0] + across[0] * u + fwd[0] * k, p[1] + across[1] * u + fwd[1] * k, base_z + v)

    front = (p[0] + fwd[0] * 30.0, p[1] + fwd[1] * 30.0, base_z + 2.0)
    behind = (p[0] - fwd[0] * 30.0, p[1] - fwd[1] * 30.0, base_z + 2.0)
    for ua, ub in zip(brk, brk[1:]):
        um = (ua + ub) / 2.0
        is_open = opening(um) is not None
        za = opening(ua) if is_open else None
        zb = opening(ub) if is_open else None
        if is_open:
            za = TUN_WALL_H if za is None else za
            zb = TUN_WALL_H if zb is None else zb
        for back, tgt in ((False, front), (True, behind)):
            if is_open:
                _face_to(mb, [q(ua, za, back), q(ub, zb, back), q(ub, top(ub), back), q(ua, top(ua), back)], mat, tgt)
            else:
                _face_to(mb, [q(ua, foot, back), q(ub, foot, back), q(ub, top(ub), back), q(ua, top(ua), back)], mat, tgt)
        _face_to(mb, [q(ua, top(ua), False), q(ub, top(ub), False), q(ub, top(ub), True), q(ua, top(ua), True)], mat,
                 q(um, top(um) + 5.0, False))
        if is_open:      # the reveal under the arch
            _face_to(mb, [q(ua, za, False), q(ub, zb, False), q(ub, zb, True), q(ua, za, True)], mat, q(um, 1.0, False))
    for k, u in enumerate(brk):
        left_open = k > 0 and opening((brk[k - 1] + u) / 2.0) is not None
        right_open = k < len(brk) - 1 and opening((u + brk[k + 1]) / 2.0) is not None
        if left_open != right_open:          # a jamb
            um = u + (-0.5 if left_open else 0.5)
            _face_to(mb, [q(u, foot, False), q(u, TUN_WALL_H, False), q(u, TUN_WALL_H, True), q(u, foot, True)], mat, q(um, 1.0, False))
    for u, sg in ((u0, -1.0), (u1, 1.0)):
        _face_to(mb, [q(u, foot, False), q(u, top(u), False), q(u, top(u), True), q(u, foot, True)], mat, q(u + sg * 5.0, 1.0, False))
    return u0, u1, top0


# ---------------- bridges ----------------
def lay_deck(plan, runs, sleepers='real', mat='Concrete'):
    """Ballasted deck under the track runs: parapets, walkways and the
    ballast trough; parallel tracks share one deck."""
    for p, a, b in runs:
        strip(plan, p, a, b, -DECK_HALF, DECK_HALF, mat, DECK_PARAPET_Z)
    for p, a, b in runs:
        strip(plan, p, a, b, -(DECK_BED + DECK_KERB), DECK_BED + DECK_KERB, mat, DECK_KERB_Z)
    lay_tracks(plan, runs, sleepers, bed='Ballast', bed_half=DECK_BED)


def pier(mb, c, d, half_w, z_top, z_bot, mat='ConcreteDark', thick=1.2):
    """Wall pier about c, its long side along the unit vector d (across the
    bridge), with a cap."""
    block(mb, c, d, half_w, thick / 2, z_bot, z_top - 0.5, mat, top=False)
    block(mb, c, d, half_w + 0.35, thick / 2 + 0.3, z_top - 0.5, z_top - 0.02, 'Concrete', bottom=True)


def arches(mb, xf, s0, s1, uL, uR, v_top, ground, span=ARCH_SPAN, pier_w=ARCH_PIER, mat='Stone', ends=(True, True), cuts=None, high=()):
    """Masonry viaduct under a deck from s0 to s1: spandrel walls at the
    offsets uL > uR with round arches between piers, the arches' soffits and
    the piers' faces. xf(s, u, v) -> world; v_top = underside of the deck
    (relative); ground(x, y) = terrain height (absolute). ends: half piers
    (abutments) at s0 / s1. cuts = the piers' stations from s0 to s1 (both
    included) where the spans are not all alike (a pier keeps off what
    passes below); high = the spans (indices) that tracks pass under: a
    flat arch, sprung ARCH_CLEAR over the ground."""
    L = s1 - s0
    n = max(1, int(round(L / span)))
    sp = L / n
    if cuts is None:
        cuts = [s0 + k * sp for k in range(n)] + [s1]
    n = len(cuts) - 1
    um = (uL + uR) / 2.0

    def zg(s):
        x, y, _z = xf(s, um, 0.0)
        return ground(x, y) - 1.5

    def q(s, u, v):
        return xf(s, u, v)

    def qa(s, u, zabs):
        x, y, _z = xf(s, u, 0.0)
        return (x, y, zabs)

    for k in range(n):
        a, b = cuts[k], cuts[k + 1]
        oa = a + (pier_w / 2 if (k > 0 or ends[0]) else 0.0)
        ob = b - (pier_w / 2 if (k < n - 1 or ends[1]) else 0.0)
        c = ob - oa
        mid = (oa + ob) / 2.0
        ztop = q(mid, um, v_top)[2]
        room = ztop - (zg(mid) + 1.5)
        r = min(c / 2.0, max(0.0, room - 1.2))
        solid = r < 1.2 or c < 2.5
        if k in high:
            r, solid = min(c / 2.0, max(0.6, room - 0.7 - ARCH_CLEAR)), False
        steps = 12
        arc = []
        if not solid:
            for i in range(steps + 1):
                th = math.pi * i / steps
                arc.append((mid - (c / 2.0) * math.cos(th), v_top - 0.7 - r + r * math.sin(th)))
        for u, sg in ((uL, 1.0), (uR, -1.0)):
            out = lambda s, v, u=u, sg=sg: q(s, u + sg * 30.0, v)          # noqa: E731
            # pier parts of the face (from the span's start to the opening and after it)
            for pa, pb in ((a, oa), (ob, b)) if not solid else ((a, b),):
                if pb - pa > 1e-6:
                    _face_to(mb, [qa(pa, u, zg(pa)), qa(pb, u, zg(pb)), q(pb, u, v_top), q(pa, u, v_top)], mat, out((pa + pb) / 2, 0.0))
            if solid:
                continue
            for (sa, va), (sb, vb) in zip(arc, arc[1:]):
                _face_to(mb, [q(sa, u, va), q(sb, u, vb), q(sb, u, v_top), q(sa, u, v_top)], mat, out((sa + sb) / 2, 0.0))
            # below the springing the opening is free; the pier sides close it
        if solid:
            continue
        for (sa, va), (sb, vb) in zip(arc, arc[1:]):
            _face_to(mb, [q(sa, uL, va), q(sb, uL, vb), q(sb, uR, vb), q(sa, uR, va)], mat, qa(mid, um, zg(mid)))
        for s_, sgn in ((oa, 1.0), (ob, -1.0)):
            vs = arc[0][1]
            _face_to(mb, [qa(s_, uL, zg(s_)), qa(s_, uR, zg(s_)), q(s_, uR, vs), q(s_, uL, vs)], mat, q(s_ + sgn * 3.0, um, vs - 1.0))


def truss(mb, xf, s0, s1, half, panel=TRUSS_PANEL, h=TRUSS_H, mat='Steel'):
    """Through truss (Warren with verticals) on both sides of a deck from
    s0 to s1, top chords joined by cross beams and wind bracing."""
    n = max(2, int(round((s1 - s0) / panel)))
    n += n % 2
    ss = [s0 + (s1 - s0) * k / n for k in range(n + 1)]
    lo, hi = 0.2, h
    for sg in (1.0, -1.0):
        u = sg * half
        for a, b in zip(ss, ss[1:]):
            beam(mb, xf(a, u, lo), xf(b, u, lo), 0.45, mat, 0.6)
        for a, b in zip(ss[1:-1], ss[2:-1]):
            beam(mb, xf(a, u, hi), xf(b, u, hi), 0.45, mat, 0.5)
        for k in range(n):
            a, b = ss[k], ss[k + 1]
            if k == 0:
                beam(mb, xf(a, u, lo), xf(b, u, hi), 0.45, mat, 0.45)
            elif k == n - 1:
                beam(mb, xf(a, u, hi), xf(b, u, lo), 0.45, mat, 0.45)
            elif k % 2 == 1:
                beam(mb, xf(a, u, hi), xf(b, u, lo), 0.3, mat)
            else:
                beam(mb, xf(a, u, lo), xf(b, u, hi), 0.3, mat)
        for s in ss[1:-1]:
            beam(mb, xf(s, u, lo), xf(s, u, hi), 0.25, mat)
    for k, s in enumerate(ss[1:-1]):
        beam(mb, xf(s, half, hi), xf(s, -half, hi), 0.3, mat, 0.4)
        if k < n - 2:
            beam(mb, xf(s, half, hi), xf(ss[k + 2], -half, hi), 0.14, mat)
            beam(mb, xf(s, -half, hi), xf(ss[k + 2], half, hi), 0.14, mat)
    for s in ss:
        beam(mb, xf(s, half, lo - 0.25), xf(s, -half, lo - 0.25), 0.35, mat, 0.5)


# ---------------- props ----------------
def signal_main(mb, base, d, lamps=('LightGreen', 'LightRed', 'LightAmber')):
    """Swiss main signal (type L): mast, black board, lamps facing -d
    (towards the approaching train); d = unit travel direction."""
    L = Local(mb, base, d)
    L.box(-0.25, 0.25, -0.25, 0.25, -0.4, 0.1, 'ConcreteDark')
    L.cyl(0, 0, 0.1, 4.6, 0.07, 'MetalDark', segs=6)
    L.box(-0.10, 0.02, -0.38, 0.38, 3.6, 5.2, 'SignalBody', bottom=True)
    for k, m in enumerate(lamps):
        L.box(-0.13, -0.09, -0.10, 0.10, 4.75 - k * 0.42, 4.95 - k * 0.42, m, bottom=True)
    L.box(-0.09, 0.01, -0.22, 0.22, 2.9, 3.4, 'SignalBody', bottom=True)          # distant board
    for y in (-0.1, 0.1):
        L.box(-0.12, -0.08, y - 0.06, y + 0.06, 3.09, 3.21, 'LightAmber', bottom=True)


def signal_dwarf(mb, base, d):
    L = Local(mb, base, d)
    L.box(-0.2, 0.2, -0.2, 0.2, -0.3, 0.05, 'ConcreteDark')
    L.box(-0.12, 0.10, -0.22, 0.22, 0.05, 0.55, 'SignalBody', bottom=True)
    for y, z in ((-0.11, 0.18), (0.11, 0.18), (-0.11, 0.42)):
        L.box(-0.14, -0.11, y - 0.05, y + 0.05, z - 0.05, z + 0.05, 'LightWhite', bottom=True)


def buffer_stop(mb, base, d):
    """Buffer stop; d points out of the track (the way a train arrives).
    The red beam faces the train at `base`, the braces stand behind it."""
    L = Local(mb, base, d)
    for y in (-RAIL_U, RAIL_U):
        beam(mb, L.w((0.12, y, RAIL_H)), L.w((0.12, y, RAIL_H + 1.0)), 0.14, 'RailSide')
        beam(mb, L.w((0.12, y, RAIL_H + 0.95)), L.w((1.6, y, RAIL_H)), 0.12, 'RailSide')
    L.box(-0.05, 0.22, -1.25, 1.25, RAIL_H + 0.80, RAIL_H + 1.15, 'BufferRed', bottom=True)
    L.box(-0.08, -0.04, -0.5, 0.5, RAIL_H + 0.85, RAIL_H + 1.10, 'MarkWhite', bottom=True)


def anchor_post(mb, base, d, sys_h=SYS_H, top=MAST_Z):
    """Where the catenary ends: a post in the track's line beyond its end,
    braced against the pull of the wires. d = unit vector along the wires
    towards the post. Returns the point the wires end at (sleeper level)."""
    L = Local(mb, base, d)
    L.box(-0.4, 0.4, -0.4, 0.4, -0.6, 0.15, 'ConcreteDark')
    L.box(-0.11, 0.11, -0.09, 0.09, 0.15, top, 'Metal')
    beam(mb, L.w((0.11, 0.0, WIRE_Z + sys_h)), L.w((3.2, 0.0, 0.1)), 0.08, 'Metal')          # the stay, away from the wires
    L.box(2.9, 3.5, -0.3, 0.3, -0.6, 0.15, 'ConcreteDark')
    for z in (WIRE_Z, WIRE_Z + sys_h):
        beam(mb, L.w((-0.6, 0.0, z)), L.w((-0.11, 0.0, z)), 0.12, 'Insulator')
    return L.w((-0.6, 0.0, 0.0))


def switch_motor(mb, base, d):
    L = Local(mb, base, d)
    L.box(-0.45, 0.45, -0.22, 0.22, 0.0, 0.32, 'MetalDark')
    L.box(-0.05, 0.05, 0.20, 1.2, 0.08, 0.14, 'MetalDark', bottom=True)


def cabinet(mb, base, d):
    L = Local(mb, base, d)
    L.box(-0.6, 0.6, -0.3, 0.3, -0.2, 0.1, 'ConcreteDark')
    L.box(-0.5, 0.5, -0.22, 0.22, 0.1, 1.5, 'Metal')


def barrier(mb, base, d, arm=4.5, up=True):
    """Level crossing barrier: post with warning lights and an arm (raised).
    d = unit vector along the arm when it is down."""
    L = Local(mb, base, d)
    L.box(-0.25, 0.25, -0.25, 0.25, -0.3, 0.1, 'ConcreteDark')
    L.box(-0.12, 0.12, -0.12, 0.12, 0.1, 1.1, 'Metal')
    a = math.radians(80.0 if up else 0.0)
    tip = (0.15 + arm * math.cos(a), 0.0, 1.0 + arm * math.sin(a))
    n = 6
    for k in range(n):
        f0, f1 = k / n, (k + 1) / n
        p0 = (0.15 + (tip[0] - 0.15) * f0, 0.0, 1.0 + (tip[2] - 1.0) * f0)
        p1 = (0.15 + (tip[0] - 0.15) * f1, 0.0, 1.0 + (tip[2] - 1.0) * f1)
        beam(mb, L.w(p0), L.w(p1), 0.09, 'BufferRed' if k % 2 == 0 else 'MarkWhite', caps=(k == n - 1))
    L.cyl(0.0, -0.3, 0.1, 2.6, 0.05, 'MetalDark', segs=6)
    L.box(-0.06, 0.0, -0.62, 0.02, 2.1, 2.62, 'SignalBody', bottom=True)
    for y in (-0.47, -0.13):
        L.box(-0.08, -0.05, y - 0.09, y + 0.09, 2.26, 2.44, 'LightRed', bottom=True)
