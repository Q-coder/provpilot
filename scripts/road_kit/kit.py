"""Road kit core: dimensions, cross-sections and the plan compositor.

Pure Python, shared by

  generate_roadkit.py   builds the kit elements in Blender (RoadKit_EU.blend,
                        glb/*.glb): the catalogue, to look at and to check
  scripts/roadnet       builds the roads of the scenery from OSM with the
                        same sections and the same drawing code, bent along
                        the real alignment (docs/ROAD_KIT.md)

How a surface is made (no z-fighting by construction)
  A road surface is drawn as a *plan*: 2D polygons in painter's order, each
  with a material and a height (asphalt, paint, kerb, sidewalk, verge ...).
  ``Plan.build`` overlays them with a constrained Delaunay triangulation and
  keeps, for every spot, only the polygon painted last. The result is ONE
  layer: paint is cut into the asphalt (same height, own material), nothing
  lies on top of anything else. Where two neighbouring regions differ in
  height (kerb, barrier, parapet) a vertical wall is generated; the outer
  boundary gets a skirt going down, except along ports. There are no bottom
  or hidden faces. Path elements are drawn straight in (s, u) = (along,
  left) and bent by a transform ``xf(s, u, z)``.

Geometry goes into a ``Sink``: anything with ``face(points, material, uvs)``.
Inside Blender the overlay uses mathutils, elsewhere shapely (GEOS); both
give a conforming mesh (neighbouring regions share their vertices).
"""
import bisect
import math

# ---------------- dimensions (metres, Swiss/European practice) ----------------
LW = 0.15                 # painted line width
LW_WIDE = 0.30            # lane line beside an acceleration / deceleration lane
EDGE_IN = 0.25            # edge line centre, in from the pavement edge
DASH_H, GAP_H = 6.0, 6.0  # motorway lane line: 6 m every 12 m
DASH_C, GAP_C = 6.0, 6.0  # country centre dash
DASH_U, GAP_U = 2.0, 4.0  # urban centre dash
SKIRT = 0.30              # outer boundary goes this far down into the terrain
ARC_TOL = 0.01            # chord error of arcs

# urban / residential: 2 x 3.0 m lanes, kerbs, sidewalks, grass verges
URB_LANE = 3.0
URB_W = 2 * URB_LANE              # 6.0 carriageway
URB_SW, URB_SH = 1.8, 0.12        # sidewalk width (kerb included) / height
URB_KERB = 0.15                   # kerb stone width
URB_VW = 2.0                      # grass verge width
URB_FILLET = 5.0                  # kerb radius at junction corners
RES_W = 5.5                       # residential street, no centre line

# country / rural: 2 x 3.25 m lanes, verges
CUN_LANE = 3.25
CUN_W = 2 * CUN_LANE              # 6.5 carriageway
CUN_VW = 2.5                      # verge width
CUN_FILLET = 8.0                  # edge radius at junction corners

# motorway 2x2 (Swiss reference carriageway W_REF = 11.0 m per direction)
HWY_LANE, HWY_SH, HWY_VERGE = 3.75, 2.5, 0.5
HWY_MED = 2.5                                   # median width
HWY_CARW = 2 * HWY_LANE + HWY_SH + 2 * HWY_VERGE  # 11.0 one direction
HWY_HALF = HWY_CARW + HWY_MED / 2                 # 12.25 -> 24.5 total
HWY_EDGE_IN = HWY_MED / 2 + HWY_VERGE             # 1.75 inner edge line
HWY_EDGE_OUT = HWY_EDGE_IN + 2 * HWY_LANE         # 9.25 outer edge line
HWY_RAIL = HWY_HALF - 0.25                        # guardrail on the verge
DECK_CLEAR = 5.6          # overpass clearance (docs/ROAD_PARTS.md)
DECK_DEPTH = 1.1          # structural deck depth, surfacing included
DECK_Z = DECK_CLEAR + DECK_DEPTH   # 6.7 upper road surface
RAMP_W = 5.0              # ramp carriageway width (one lane)
RAMP_DEPTH = 0.9          # ramp deck depth
RAMP_RAIL = RAMP_W / 2 - 0.10
PARAPET_KERB, PARAPET_W, PARAPET_H = 0.4, 0.4, 0.90   # bridge edge

# entry / exit lanes (docs/ROAD_BLOCKS.md)
ACC, DEC, TAPER = 200.0, 150.0, 75.0
GORE, SLIP_TAIL = 60.0, 15.0     # painted nose length, plain run-out

STRAIGHT_L = 50.0
# tunnel (a tube per carriageway; no hard shoulder inside)
TUN_WALK = 1.0            # raised walkway on both sides
TUN_WALK_H = 0.25
TUN_WALL_H = 3.0          # vertical wall up to the springing of the vault
TUN_RISE_MIN = 2.4        # vault rise: at least this, else TUN_RISE_K x width
TUN_RISE_K = 0.24
TUN_SHELL = 0.6           # lining thickness (outer shell where the tube shows)
TUN_LAMP_W = 0.35         # two light bands in the vault
TUN_WING = 3.0            # portal wall beside the tube
TUN_HEAD = 1.6            # portal wall above the vault's outside
TUN_PORTAL_T = 0.8        # portal wall thickness
ZEBRA_STRIPE = 0.5        # stripes run along the travel direction,
ZEBRA_PITCH = 1.0         # side by side across the carriageway
ZEBRA_LEN = 4.0           # crossing length along the travel direction
ZEBRA_MAT = 'MarkWhite'   # 'MarkYellow' for Switzerland
STOP_W = 0.4              # stop line thickness

MAT_DEFS = {
    'Asphalt':      ((0.045, 0.045, 0.050, 1), 0.95, 0.0),
    'Concrete':     ((0.42, 0.42, 0.40, 1), 0.90, 0.0),
    'ConcreteDark': ((0.28, 0.28, 0.27, 1), 0.90, 0.0),
    'Kerb':         ((0.50, 0.50, 0.48, 1), 0.85, 0.0),
    'MarkWhite':    ((0.85, 0.85, 0.82, 1), 0.70, 0.0),
    'MarkYellow':   ((0.85, 0.65, 0.05, 1), 0.70, 0.0),
    'Grass':        ((0.10, 0.22, 0.07, 1), 0.95, 0.0),
    'Sidewalk':     ((0.38, 0.37, 0.35, 1), 0.90, 0.0),
    'Metal':        ((0.55, 0.56, 0.58, 1), 0.45, 0.8),
    'MetalDark':    ((0.22, 0.23, 0.25, 1), 0.50, 0.7),
    'LampGlow':     ((1.00, 0.90, 0.60, 1), 0.40, 0.0),
    'LightRed':     ((0.90, 0.05, 0.05, 1), 0.30, 0.0),
    'LightAmber':   ((0.95, 0.60, 0.05, 1), 0.30, 0.0),
    'LightGreen':   ((0.05, 0.75, 0.20, 1), 0.30, 0.0),
    'TunnelWalk':   ((0.36, 0.36, 0.34, 1), 0.90, 0.0),
    'TunnelWall':   ((0.60, 0.61, 0.58, 1), 0.60, 0.0),
    'TunnelVault':  ((0.16, 0.16, 0.16, 1), 0.95, 0.0),
    'TunnelLamp':   ((1.00, 0.93, 0.75, 1), 0.40, 0.0),
    'SignalBody':   ((0.10, 0.10, 0.11, 1), 0.60, 0.0),
}
# Materials that emit light.
EMISSIVE = {'LampGlow', 'LightRed', 'LightAmber', 'LightGreen', 'TunnelLamp'}


# ---------------- small 2D helpers ----------------
def smooth(t):
    """Smoothstep 0..1 with level ends."""
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def _poly_area(pts):
    """Signed area; positive for CCW."""
    a = 0.0
    n = len(pts)
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        a += x0 * y1 - x1 * y0
    return a / 2.0


def ensure_ccw(pts):
    return pts if _poly_area(pts) > 0 else list(reversed(pts))


def arc_n(r, sweep_deg):
    """Segment count of an arc for the chord tolerance."""
    step = math.degrees(2.0 * math.acos(max(0.0, 1.0 - ARC_TOL / max(r, 0.1))))
    step = max(1.0, min(step, 10.0))
    return max(2, int(math.ceil(abs(sweep_deg) / step)))


class Frame:
    """Local 2D frame: s along direction d, u to the left of it."""

    def __init__(self, o=(0.0, 0.0), d=(1.0, 0.0)):
        self.o, self.d = o, d
        self.n = (-d[1], d[0])

    def pt(self, s, u):
        return (self.o[0] + s * self.d[0] + u * self.n[0],
                self.o[1] + s * self.d[1] + u * self.n[1])


WORLD = Frame()


def arc_pts(c, r, a0, a1, n, fr=WORLD):
    """n+1 points of an arc (degrees) about c, in frame coordinates."""
    out = []
    for i in range(n + 1):
        a = math.radians(a0 + (a1 - a0) * i / n)
        out.append(fr.pt(c[0] + r * math.cos(a), c[1] + r * math.sin(a)))
    return out


def fit_dashes(s0, s1, dash, gap):
    """Dash intervals over [s0, s1] with half a gap at both ends, the period
    stretched to fit, so the pattern runs evenly across element joints."""
    length = s1 - s0
    if length < 1.0:
        return []
    n = max(1, int(round(length / (dash + gap))))
    period = length / n
    d = min(dash, period * 0.5)
    return [(s0 + i * period + (period - d) / 2.0,
             s0 + i * period + (period + d) / 2.0) for i in range(n)]


# ---------------- geometry sink ----------------
class Sink:
    """Receives faces with explicit winding (counter-clockwise seen from
    outside), a material name and UVs. Subclasses implement ``face``."""

    def face(self, pts, mat, uvs=None):
        raise NotImplementedError

    def wall(self, a_top, a_bot, b_bot, b_top, mat, ua, ub):
        self.face([a_top, a_bot, b_bot, b_top], mat,
                  [(ua, a_top[2]), (ua, a_bot[2]), (ub, b_bot[2]),
                   (ub, b_top[2])])

    def prism(self, pts, z0, z1, mat, top=True, bottom=False):
        """Vertical prism over a 2D polygon; caps only where asked. z0 / z1
        may be per-point lists (a pier standing on sloping ground)."""
        pts = ensure_ccw(list(pts))
        n = len(pts)
        z0 = z0 if isinstance(z0, (list, tuple)) else [z0] * n
        z1 = z1 if isinstance(z1, (list, tuple)) else [z1] * n
        d = 0.0
        for i in range(n):
            j = (i + 1) % n
            a, b = pts[i], pts[j]
            l = math.hypot(b[0] - a[0], b[1] - a[1])
            self.wall((a[0], a[1], z1[i]), (a[0], a[1], z0[i]),
                      (b[0], b[1], z0[j]), (b[0], b[1], z1[j]), mat, d, d + l)
            d += l
        if top:
            self.face([(p[0], p[1], z) for p, z in zip(pts, z1)], mat)
        if bottom:
            self.face([(p[0], p[1], z) for p, z in
                       reversed(list(zip(pts, z0)))], mat)

    def box(self, x0, x1, y0, y1, z0, z1, mat, top=True, bottom=False):
        self.prism([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], z0, z1, mat,
                   top, bottom)

    def cyl(self, cx, cy, z0, z1, r, mat, segs=12, top=True, bottom=False):
        self.prism([(cx + r * math.cos(2 * math.pi * i / segs),
                     cy + r * math.sin(2 * math.pi * i / segs))
                    for i in range(segs)], z0, z1, mat, top, bottom)

    def sweep(self, path, profile, mat, caps=True, skip=()):
        """Sweep a 2D profile (u = left, v = up; counter-clockwise seen
        against the travel direction) along a 3D path. Profile edges listed
        in `skip` are left open (e.g. the underside)."""
        n, m = len(path), len(profile)
        rings = []
        for i, p in enumerate(path):
            q0, q1 = path[max(i - 1, 0)], path[min(i + 1, n - 1)]
            tx, ty = q1[0] - q0[0], q1[1] - q0[1]
            l = math.hypot(tx, ty)
            tx, ty = (tx / l, ty / l) if l > 1e-9 else (1.0, 0.0)
            rings.append([(p[0] - ty * u, p[1] + tx * u, p[2] + v)
                          for u, v in profile])
        for i in range(n - 1):
            for k in range(m):
                if k in skip:
                    continue
                k2 = (k + 1) % m
                self.face([rings[i][k], rings[i][k2], rings[i + 1][k2],
                           rings[i + 1][k]], mat)
        if caps:
            self.face(list(reversed(rings[0])), mat)
            self.face(rings[-1], mat)


def port(name, pos, heading, section):
    """Port record: position, heading out of the element (deg), section."""
    return {'name': name,
            'pos': [round(pos[0], 4), round(pos[1], 4),
                    round(pos[2] if len(pos) > 2 else 0.0, 4)],
            'heading': round(heading % 360.0, 3), 'section': section}


# ---------------- polygon overlay ----------------
def overlay_mathutils(regs):
    """(vertices [(x, y)], triangles [(a, b, c)], owner region per triangle)."""
    from mathutils import Vector
    from mathutils.geometry import delaunay_2d_cdt
    coords, faces = [], []
    for pts in regs:
        base = len(coords)
        coords.extend(Vector(p) for p in pts)
        faces.append(list(range(base, base + len(pts))))
    v, _e, tris, _ov, _oe, orig = delaunay_2d_cdt(coords, [], faces, 1, 1e-5)
    out_t, out_o = [], []
    for tri, of in zip(tris, orig):
        if of and len(tri) == 3:
            out_t.append(tuple(tri))
            out_o.append(max(of))
    return [(p.x, p.y) for p in v], out_t, out_o


def overlay_shapely(regs, grid=1e-5):
    """The same with GEOS: node all outlines on a 10 micron grid, polygonize,
    give every face the last region that contains it, triangulate the faces
    (their shared edges carry the same vertices on both sides)."""
    import numpy as np
    import shapely
    rings = np.array([shapely.LinearRing(p) for p in regs], dtype=object)
    noded = shapely.union_all(rings, grid_size=grid)
    faces = shapely.get_parts(shapely.polygonize([noded]))
    faces = faces[shapely.area(faces) > 1e-9]
    if len(faces) == 0:
        return [], [], []
    polys = shapely.polygons(rings)
    tree = shapely.STRtree(polys)
    reps = shapely.point_on_surface(faces)
    fi, ri = tree.query(reps, predicate='within')
    owner = np.full(len(faces), -1, dtype=np.int64)
    np.maximum.at(owner, fi, ri)
    keep = owner >= 0
    faces, owner = faces[keep], owner[keep]
    tri_coll = shapely.constrained_delaunay_triangles(faces)
    parts, idx = shapely.get_parts(tri_coll, return_index=True)
    if len(parts) == 0:
        return [], [], []
    xy = shapely.get_coordinates(parts).reshape(-1, 4, 2)[:, :3, :]
    keys = np.round(xy.reshape(-1, 2) / grid).astype(np.int64)
    uniq, inv = np.unique(keys, axis=0, return_inverse=True)
    verts = [(float(a) * grid, float(b) * grid) for a, b in uniq]
    tris = [tuple(int(k) for k in t) for t in np.asarray(inv).reshape(-1, 3)]
    return verts, tris, [int(o) for o in owner[idx]]


def overlay(regs):
    try:
        import mathutils.geometry as _g
        if hasattr(_g, 'delaunay_2d_cdt'):
            return overlay_mathutils(regs)
    except ImportError:
        pass
    return overlay_shapely(regs)


# ---------------- plan compositor ----------------
class Plan:
    """2D regions in painter's order -> one single-layer surface.

    A region is (polygon, material, height). Later regions replace earlier
    ones where they overlap; material None erases. `xf(x, y, z)` bends the
    finished geometry (path elements are drawn straight along +X).
    After ``build``, ``boundary`` lists the outer edges that are not ports:
    (p, q, height) in plan coordinates, the outside on the right of p -> q."""

    def __init__(self, xf=None, skirt=SKIRT, skirt_mat=None, soffit=None):
        self.regs = []
        self.ports = []
        self.xf = xf
        self.skirt = skirt
        self.skirt_mat = skirt_mat
        self.soffit = soffit
        self.boundary = []
        self.prepare = None       # called with the overlay's vertices [(x, y)] before xf is used (batch a height lookup)

    # ---- drawing ----
    def poly(self, pts, mat, z=0.0, fr=None):
        if fr is not None:
            pts = [fr.pt(s, u) for s, u in pts]
        clean = []
        for p in pts:
            if not clean or math.hypot(p[0] - clean[-1][0],
                                       p[1] - clean[-1][1]) > 1e-6:
                clean.append((float(p[0]), float(p[1])))
        if len(clean) > 1 and math.hypot(clean[0][0] - clean[-1][0],
                                         clean[0][1] - clean[-1][1]) < 1e-6:
            clean.pop()
        if len(clean) < 3 or abs(_poly_area(clean)) < 1e-8:
            return
        self.regs.append((ensure_ccw(clean), mat, z))

    def strip(self, fr, s0, s1, u0, u1, mat, z=0.0, cuts=()):
        """Rectangle in a frame, split at the stations in `cuts`."""
        u0, u1 = min(u0, u1), max(u0, u1)
        ss = [s0] + [c for c in cuts if s0 + 1e-6 < c < s1 - 1e-6] + [s1]
        for a, b in zip(ss, ss[1:]):
            self.poly([(a, u0), (b, u0), (b, u1), (a, u1)], mat, z, fr)

    def arc(self, c, r0, r1, a0, a1, mat, z=0.0, n=None, fr=WORLD):
        """Band between two radii of an arc (degrees) about c."""
        r0, r1 = min(r0, r1), max(r0, r1)
        if n is None:
            n = arc_n(r1, a1 - a0)
        outer = arc_pts(c, r1, a0, a1, n, fr)
        inner = arc_pts(c, r0, a0, a1, n, fr)
        for i in range(n):
            self.poly([inner[i], outer[i], outer[i + 1], inner[i + 1]],
                      mat, z)

    def disc(self, c, r, mat, z=0.0, n=None):
        n = n or 4 * int(math.ceil(arc_n(r, 360.0) / 4.0))
        self.poly(arc_pts(c, r, 0.0, 360.0, n)[:-1], mat, z)

    def port(self, a, b):
        """The boundary along segment a-b stays open (no skirt)."""
        self.ports.append((a, b))

    # ---- meshing ----
    def _on_port(self, p, q):
        for a, b in self.ports:
            dx, dy = b[0] - a[0], b[1] - a[1]
            l2 = dx * dx + dy * dy
            ok = True
            for x, y in (p, q):
                t = ((x - a[0]) * dx + (y - a[1]) * dy) / l2
                if (t < -1e-4 or t > 1.0 + 1e-4 or math.hypot(
                        a[0] + t * dx - x, a[1] + t * dy - y) > 1e-3):
                    ok = False
                    break
            if ok:
                return True
        return False

    def build(self, mb):
        self.boundary = []
        if not self.regs:
            return
        v, tris, owner = overlay([r[0] for r in self.regs])
        if self.prepare is not None:
            self.prepare(v)
        xf = self.xf or (lambda x, y, z: (x, y, z))
        kept = []                       # (a, b, c, mat, z), CCW
        edge = {}                       # directed edge -> index in kept
        for tri, of in zip(tris, owner):
            _pts, mat, z = self.regs[of]
            if mat is None:
                continue
            a, b, c = tri
            cr = ((v[b][0] - v[a][0]) * (v[c][1] - v[a][1])
                  - (v[b][1] - v[a][1]) * (v[c][0] - v[a][0]))
            if abs(cr) < 1e-10:
                continue
            if cr < 0:
                b, c = c, b
            k = len(kept)
            kept.append((a, b, c, mat, z))
            edge[(a, b)] = edge[(b, c)] = edge[(c, a)] = k
        floor = -(self.skirt or 0.0)
        for a, b, c, mat, z in kept:
            ids = (a, b, c)
            uv = [v[i] for i in ids]
            mb.face([xf(v[i][0], v[i][1], z) for i in ids], mat, uv)
            if self.soffit:
                mb.face([xf(v[i][0], v[i][1], floor) for i in (a, c, b)],
                        self.soffit, [uv[0], uv[2], uv[1]])
            for p, q in ((a, b), (b, c), (c, a)):
                other = edge.get((q, p))
                P, Q = v[p], v[q]
                if other is None:
                    if self._on_port(P, Q):
                        continue
                    self.boundary.append((P, Q, z))
                    if not self.skirt or self.skirt <= 0:
                        continue
                    zb, wmat = floor, self.skirt_mat or mat
                else:
                    zb, wmat = kept[other][4], mat
                    if z - zb < 1e-6:
                        continue
                mb.wall(xf(P[0], P[1], z), xf(P[0], P[1], zb),
                        xf(Q[0], Q[1], zb), xf(Q[0], Q[1], z), wmat,
                        P[0] + P[1], Q[0] + Q[1])


# ---------------- cross-sections of the kit elements ----------------
# A section is the one description of a road class: spans (u0, u1, material,
# height) across the full width and lines (name, u, width, material, dash).
# u is the offset to the left of the axis. Every element takes its ports
# from these, which is why they fit together.
def _section(name, half, spans, lines):
    return {'name': name, 'half': half, 'spans': spans, 'lines': lines,
            'full': max(max(abs(s[0]), abs(s[1])) for s in spans)}


def sec_urban(centre=True):
    h = URB_W / 2
    spans = [(-h, h, 'Asphalt', 0.0)]
    for sg in (1, -1):
        spans += [(sg * h, sg * (h + URB_KERB), 'Kerb', URB_SH),
                  (sg * (h + URB_KERB), sg * (h + URB_SW), 'Sidewalk', URB_SH),
                  (sg * (h + URB_SW), sg * (h + URB_SW + URB_VW), 'Grass',
                   URB_SH)]
    lines = [('centre', 0.0, LW, 'MarkWhite', (DASH_U, GAP_U))] if centre else []
    return _section('urban', h, spans, lines)


def sec_country():
    h = CUN_W / 2
    spans = [(-h, h, 'Asphalt', 0.0)]
    lines = [('centre', 0.0, LW, 'MarkWhite', (DASH_C, GAP_C))]
    for sg, sfx in ((1, 'L'), (-1, 'R')):
        spans.append((sg * h, sg * (h + CUN_VW), 'Grass', 0.0))
        lines.append(('edge' + sfx, sg * (h - EDGE_IN), LW, 'MarkWhite', None))
    return _section('country', h, spans, lines)


def sec_motorway(bridge=False):
    """2x2 motorway: stepped concrete barrier in the 2.5 m median; each
    direction 0.5 strip + 2 x 3.75 lanes + 2.5 hard shoulder + 0.5 verge.
    The outer edge line lies 3.0 m inside the pavement edge. On a bridge
    the verge is deck concrete with a kerb and a parapet outside it."""
    spans, lines = [], []
    pave = HWY_HALF - HWY_VERGE
    for sg, sfx in ((1, 'L'), (-1, 'R')):
        spans += [(0.0, sg * 0.12, 'Concrete', 0.80),
                  (sg * 0.12, sg * 0.30, 'Concrete', 0.25),
                  (sg * 0.30, sg * pave, 'Asphalt', 0.0)]
        if bridge:
            spans += [(sg * pave, sg * HWY_HALF, 'Concrete', 0.0),
                      (sg * HWY_HALF, sg * (HWY_HALF + 0.4), 'Concrete', 0.15),
                      (sg * (HWY_HALF + 0.4), sg * (HWY_HALF + 0.8),
                       'Concrete', 0.90)]
        else:
            spans.append((sg * pave, sg * HWY_HALF, 'Grass', 0.0))
        lines += [('edge_in' + sfx, sg * HWY_EDGE_IN, LW, 'MarkWhite', None),
                  ('lane' + sfx, sg * (HWY_EDGE_IN + HWY_LANE), LW,
                   'MarkWhite', (DASH_H, GAP_H)),
                  ('edge_out' + sfx, sg * HWY_EDGE_OUT, LW, 'MarkWhite', None)]
    return _section('motorway_bridge' if bridge else 'motorway', pave, spans,
                    lines)


def sec_ramp():
    h = RAMP_W / 2
    return _section('ramp', h, [(-h, h, 'Asphalt', 0.0)],
                    [('edgeL', h - EDGE_IN, LW, 'MarkWhite', None),
                     ('edgeR', -(h - EDGE_IN), LW, 'MarkWhite', None)])


# ---------------- road styles (what OSM roads are built from) ----------------
# A style is a road class of the kit as a recipe: the lane band (between
# the edge lines), the paved margins outside it and what stands outside the
# pavement. `road_section` turns a style plus what a particular road says
# (lanes, one-way, sidewalks, bridge) into numbers. scripts/roadnet/mapping.py
# decides which OSM road gets which style.
#   lane      lane width inside the band
#   one       band width of a single one-way lane
#   lanes     default lane count two-way / one-way
#   margin    paved margin left / right of the band (one-way: left / right
#             of travel; two-way: the same on both sides = the right value)
#   edge      solid edge lines on the band's sides
#   centre    dash of the centre line of a two-lane two-way road, or None
#   lane_dash dash of lane lines
#   side      'verge' | 'kerb' (kerb and sidewalk) | 'motorway' (verge, rail)
STYLES = {
    'motorway':    dict(lane=HWY_LANE, one=HWY_LANE, lanes=(4, 2), margin=(HWY_VERGE, HWY_SH + HWY_VERGE),
                        edge=True, centre=None, lane_dash=(DASH_H, GAP_H), side='motorway'),
    'ramp':        dict(lane=3.5, one=RAMP_W - 2 * EDGE_IN, lanes=(2, 1), margin=(EDGE_IN, EDGE_IN),
                        edge=True, centre=None, lane_dash=(DASH_H, GAP_H), side='verge', verge=0.5),
    'main':        dict(lane=3.25, one=3.75, lanes=(2, 1), margin=(EDGE_IN, EDGE_IN),
                        edge=True, centre=(DASH_C, GAP_C), lane_dash=(DASH_C, GAP_C), side='verge'),
    'country':     dict(lane=CUN_LANE - EDGE_IN, one=3.5, lanes=(2, 1), margin=(EDGE_IN, EDGE_IN),
                        edge=True, centre=(DASH_C, GAP_C), lane_dash=(DASH_C, GAP_C), side='verge'),
    'minor':       dict(lane=2.75, one=3.5, lanes=(2, 1), margin=(EDGE_IN, EDGE_IN),
                        edge=False, centre=(DASH_C, GAP_C), lane_dash=(DASH_C, GAP_C), side='verge'),
    'lane':        dict(lane=2.5, one=3.5, lanes=(2, 1), margin=(0.0, 0.0),
                        edge=False, centre=None, lane_dash=None, side='verge', verge=1.0),
    'service':     dict(lane=1.75, one=3.5, lanes=(2, 1), margin=(0.0, 0.0),
                        edge=False, centre=None, lane_dash=None, side='verge', verge=0.5),
    'urban':       dict(lane=URB_LANE, one=3.5, lanes=(2, 1), margin=(0.0, 0.0),
                        edge=False, centre=(DASH_U, GAP_U), lane_dash=(DASH_U, GAP_U), side='kerb'),
    'residential': dict(lane=RES_W / 2, one=3.5, lanes=(2, 1), margin=(0.0, 0.0),
                        edge=False, centre=None, lane_dash=None, side='kerb'),
}


def road_section(style, lanes=0, oneway=False, sidewalk=(True, True),
                 bridge=False, verge=None, tunnel=False):
    """Numbers of one road: dict with
      band        width of the lane band, lanes, lane_w
      ml, mr      paved margin left / right of the band
      edge        edge lines on the band's sides
      centre      dash of the centre line or None, lane_dash
      out_l/out_r [(width, material, height)] outwards from the pavement edge
      rail_l/r    guardrail, metres outside the pavement edge, or None
    tunnel: the road inside a tube (`tunnel_tube`): no hard shoulder, a
    raised walkway on both sides up to the walls."""
    st = STYLES[style]
    n = lanes if lanes > 0 else st['lanes'][1 if oneway else 0]
    n = max(1, min(n, 6))
    if oneway:
        lw = st['one'] if n == 1 else st['lane']
        ml, mr = st['margin']
    else:
        lw = st['lane']
        ml = mr = st['margin'][1] if style != 'motorway' else st['margin'][0]
    if not oneway and n == 1:
        lw = max(lw, 3.8)                 # single-track road
    if tunnel:
        ml, mr = min(ml, HWY_VERGE), min(mr, HWY_VERGE)   # no hard shoulder
    band = n * lw
    rail_l = rail_r = None
    out = []
    for i in (0, 1):
        if tunnel:
            out.append([(TUN_WALK, 'TunnelWalk', TUN_WALK_H)])
        elif bridge:
            out.append([(PARAPET_KERB, 'Concrete', 0.15),
                        (PARAPET_W, 'Concrete', PARAPET_H)])
        elif st['side'] == 'kerb':
            if sidewalk[i]:
                out.append([(URB_KERB, 'Kerb', URB_SH),
                            (URB_SW - URB_KERB, 'Sidewalk', URB_SH)])
            else:
                out.append([(URB_KERB, 'Kerb', URB_SH), (0.5, 'Grass', URB_SH)])
        elif st['side'] == 'motorway':
            out.append([(HWY_VERGE if verge is None else max(verge, HWY_VERGE),
                         'Grass', 0.0)])
        else:
            out.append([(st.get('verge', CUN_VW) if verge is None
                         else min(verge, st.get('verge', CUN_VW)), 'Grass', 0.0)])
    if st['side'] == 'motorway' and not bridge and not tunnel:
        rail_l = rail_r = HWY_VERGE / 2
    centre = st['centre'] if (not oneway and n == 2) else None
    return {'style': style, 'lanes': n, 'lane_w': lw, 'band': band,
            'oneway': bool(oneway), 'ml': ml, 'mr': mr, 'edge': st['edge'],
            'centre': centre, 'lane_dash': st['lane_dash'],
            'out_l': out[0], 'out_r': out[1], 'rail_l': rail_l,
            'rail_r': rail_r, 'bridge': bool(bridge), 'tunnel': bool(tunnel)}


def section_of(rs, name=None):
    """A road_section as a kit section (spans and lines about the middle of
    the pavement), for elements drawn with `lay`."""
    w = rs['ml'] + rs['band'] + rs['mr']
    left = w / 2                               # u of the left pavement edge
    spans = [(-left, left, 'Asphalt', 0.0)]
    for sg, outs in ((1, rs['out_l']), (-1, rs['out_r'])):
        u = left
        for ww, mat, z in outs:
            spans.append((sg * u, sg * (u + ww), mat, z))
            u += ww
    b0 = left - rs['ml']                       # band's left side
    lines = []
    if rs['edge']:
        lines += [('edgeL', b0, LW, 'MarkWhite', None),
                  ('edgeR', b0 - rs['band'], LW, 'MarkWhite', None)]
    n = rs['lanes']
    for k in range(1, n):
        u = b0 - k * rs['lane_w']
        if not rs['oneway'] and k * 2 == n:
            dash = rs['centre'] if n == 2 else None
            if n == 2 and dash is None:
                continue
            lines.append(('centre', u, LW, 'MarkWhite', dash))
        elif rs['lane_dash']:
            lines.append(('lane%d' % k, u, LW, 'MarkWhite', rs['lane_dash']))
    sec = _section(name or rs['style'], left, spans, lines)
    sec['rs'] = rs
    return sec


def lay(plan, fr, s0, s1, sec, cuts=(), side=0, skip=()):
    """Draw a section from s0 to s1 in a frame. side = +1 / -1 draws only
    what lies outside the pavement on the left / right (kerb, sidewalk,
    verge) plus that side's edge line."""
    h = sec['half']
    for u0, u1, mat, z in sec['spans']:
        mid = (u0 + u1) / 2.0
        if side and not (abs(mid) > h and mid * side > 0):
            continue
        plan.strip(fr, s0, s1, u0, u1, mat, z, cuts)
    for name, u, w, mat, dash in sec['lines']:
        if name in skip or (side and not (name.startswith('edge')
                                          and u * side > 0)):
            continue
        lay_line(plan, fr, s0, s1, u, w, mat, dash, cuts)


def lay_line(plan, fr, s0, s1, u, w=LW, mat='MarkWhite', dash=None, cuts=()):
    runs = fit_dashes(s0, s1, *dash) if dash else [(s0, s1)]
    for a, b in runs:
        plan.strip(fr, a, b, u - w / 2, u + w / 2, mat, 0.0, cuts)


def lay_ports(plan, fr, sec, *stations):
    w = sec['full'] + 0.05
    for s in stations:
        plan.port(fr.pt(s, -w), fr.pt(s, w))


def teeth(plan, fr, s_base, s_apex, u0, u1, base=0.5, pitch=0.75):
    """Give-way line: a row of triangles across u0..u1, bases at s_base,
    tips at s_apex (pointing at the driver who has to wait)."""
    n = max(1, int((u1 - u0 + pitch - base) / pitch))
    start = (u0 + u1) / 2.0 - (n - 1) * pitch / 2.0
    for k in range(n):
        u = start + k * pitch
        plan.poly([(s_base, u - base / 2), (s_base, u + base / 2),
                   (s_apex, u)], 'MarkWhite', 0.0, fr)


def zebra(plan, fr, s0, s1, h, u_mid=0.0):
    """Zebra crossing over a carriageway of half-width h about u_mid:
    stripes along the travel direction, side by side across the road."""
    n = int((2 * h - ZEBRA_STRIPE) / ZEBRA_PITCH) + 1
    start = u_mid - (n - 1) * ZEBRA_PITCH / 2.0
    for k in range(n):
        u = start + k * ZEBRA_PITCH
        plan.strip(fr, s0, s1, u - ZEBRA_STRIPE / 2, u + ZEBRA_STRIPE / 2,
                   ZEBRA_MAT)


# ---------------- path transforms ----------------
def ident_xf(z0=0.0):
    return lambda x, y, z: (x, y, z + z0)


def arc_xf(radius, rise=0.0, length=1.0):
    """Left turn about (0, R): the element starts at the origin heading +X.
    `rise` is gained over `length` with level ends."""
    def xf(s, u, z):
        a = s / radius
        r = radius - u
        return (r * math.sin(a), radius - r * math.cos(a),
                z + rise * smooth(s / length))
    return xf


def polyline_xf(pts, rise=0.0, zs=None, normals=None):
    """Follow a dense 2D polyline by arc length; returns (xf, length).
    zs = height per point (else `rise` with level ends); normals = unit
    LEFT normal per point (else from the neighbours)."""
    pts = [(float(p[0]), float(p[1])) for p in pts]
    cum = [0.0]
    for a, b in zip(pts, pts[1:]):
        cum.append(cum[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    total = cum[-1]
    n = len(pts)
    if normals is None:
        normals = []
        for i in range(n):
            a, b = pts[max(i - 1, 0)], pts[min(i + 1, n - 1)]
            l = math.hypot(b[0] - a[0], b[1] - a[1]) or 1.0
            normals.append((-(b[1] - a[1]) / l, (b[0] - a[0]) / l))

    def xf(s, u, z):
        sc = max(0.0, min(s, total))
        i = max(1, min(bisect.bisect_left(cum, sc), n - 1))
        f = (sc - cum[i - 1]) / max(1e-9, cum[i] - cum[i - 1])
        px = pts[i - 1][0] + (pts[i][0] - pts[i - 1][0]) * f
        py = pts[i - 1][1] + (pts[i][1] - pts[i - 1][1]) * f
        nx = normals[i - 1][0] + (normals[i][0] - normals[i - 1][0]) * f
        ny = normals[i - 1][1] + (normals[i][1] - normals[i - 1][1]) * f
        if zs is None:
            zz = z + rise * smooth(s / total)
        else:
            zz = z + zs[i - 1] + (zs[i] - zs[i - 1]) * f
        return (px + nx * u, py + ny * u, zz)
    return xf, total


def stations(s0, s1, step):
    n = max(1, int(math.ceil((s1 - s0) / step - 1e-9)))
    return [s0 + (s1 - s0) * i / n for i in range(n + 1)]


def xf_port(name, xf, s, section, out=True):
    """Port of a path element at station s (heading from the transform)."""
    a, b = xf(s - 0.01, 0.0, 0.0), xf(s + 0.01, 0.0, 0.0)
    hd = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))
    return port(name, xf(s, 0.0, 0.0), hd if out else hd + 180.0, section)


# ---------------- tunnel ----------------
# A tube is drawn around a road whose section has `tunnel`: the roadway and
# the walkways are the plan's, the lining starts on the walkways' outer
# edges (uL > uR, metres left of the axis). Everything is given in path
# coordinates (s, u, v = up from the road) and bent by the element's xf.
def tunnel_rise(uL, uR):
    return max(TUN_RISE_MIN, TUN_RISE_K * (uL - uR))


def tunnel_profile(uL, uR, grow=0.0, foot=TUN_WALK_H):
    """Lining from the left wall's foot over the vault to the right wall's
    foot: [(u, v)] and the material of every segment. grow > 0 gives the
    outside of the shell (one material)."""
    c, a = (uL + uR) / 2.0, (uL - uR) / 2.0 + grow
    b = tunnel_rise(uL, uR) + grow
    angs = set(range(0, 181, 15))
    lamps = []
    da = math.degrees(TUN_LAMP_W / 2.0 / max(a - grow, b - grow))
    for mid in (62.0, 118.0):                        # the same points inside and outside
        lamps.append((mid - da, mid + da))
        angs = {x for x in angs if not (mid - da - 4.0 < x < mid + da + 4.0)}
        angs |= {mid - da, mid + da}
    angs = sorted(angs)                              # 0 (left, u = c + a) .. 180 (right)
    pts = [(c + a, foot)]
    mats = ['TunnelWall']
    for k, an in enumerate(angs):
        r = math.radians(an)
        pts.append((c + a * math.cos(r), TUN_WALL_H + b * math.sin(r)))
        if k + 1 < len(angs):
            mid = (an + angs[k + 1]) / 2.0
            mats.append('TunnelLamp' if not grow and any(l0 < mid < l1 for l0, l1 in lamps)
                        else 'TunnelVault')
    pts.append((c - a, foot))
    mats.append('TunnelWall')
    # pts run left wall foot, left springing .. right springing, right foot;
    # the first point above is the left one: u = c + a
    return pts, mats


def _face_to(mb, pts, mat, target, toward=True, uvs=None):
    """Face whose front looks towards `target` (or away from it)."""
    ax, ay, az = (pts[1][i] - pts[0][i] for i in range(3))
    bx, by, bz = (pts[-1][i] - pts[0][i] for i in range(3))
    n = (ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx)
    cx = [sum(p[i] for p in pts) / len(pts) for i in range(3)]
    d = sum(n[i] * (target[i] - cx[i]) for i in range(3))
    if (d > 0) != toward:
        pts = list(reversed(pts))
        uvs = list(reversed(uvs)) if uvs else None
    mb.face(pts, mat, uvs)


def tunnel_tube(mb, xf, ss, uL, uR, shell=None, roof=None, caps=(False, False), bank=None):
    """Lining of a tube over the stations ss (walls at uL[i] > uR[i]).
    shell: None, or a list of booleans per station interval: there the
    outside is drawn too (walls down to 1 m under the road, roof).
    roof(s, u, point) -> (z, material) lets the caller lift the shell's roof
    (a lid up to the terrain). caps: close the ring between lining and
    shell at the first / last station. bank = (out, down, material; out may
    be a function (station index or None for the full width, side)): an
    earth bank from the shell's springing outwards and down, so a tube that
    shows is a covered mound and not a bare pipe."""
    n = len(ss)
    rings, orings, mats = [], [], None
    for i, s in enumerate(ss):
        pts, mats = tunnel_profile(uL[i], uR[i])
        rings.append([xf(s, u, v) for u, v in pts])
        opts, _m = tunnel_profile(uL[i], uR[i], grow=TUN_SHELL, foot=-1.0)
        ring = []
        for k, (u, v) in enumerate(opts):
            p = xf(s, u, v)
            m = 'Concrete'
            if roof is not None and 0 < k < len(opts) - 1:
                z, m = roof(s, u, p)
                p = (p[0], p[1], z)
            ring.append((p, m))
        orings.append(ring)
    cum = [0.0]
    for (u0, v0), (u1, v1) in zip(*(lambda q: (q, q[1:]))(tunnel_profile(uL[0], uR[0])[0])):
        cum.append(cum[-1] + math.hypot(u1 - u0, v1 - v0))
    for i in range(n - 1):
        mid = xf((ss[i] + ss[i + 1]) / 2.0, (uL[i] + uR[i]) / 2.0, 1.5)
        for k, mat in enumerate(mats):
            _face_to(mb, [rings[i][k], rings[i][k + 1], rings[i + 1][k + 1], rings[i + 1][k]], mat, mid,
                     uvs=[(cum[k], ss[i]), (cum[k + 1], ss[i]), (cum[k + 1], ss[i + 1]), (cum[k], ss[i + 1])])
        if shell is not None and shell[i]:
            m = len(orings[i])
            for k in range(m - 1):
                a0, a1, b0, b1 = orings[i][k], orings[i][k + 1], orings[i + 1][k], orings[i + 1][k + 1]
                mat = 'Concrete'
                if 0 < k < m - 2:
                    mat = a0[1] if a0[1] == a1[1] == b0[1] == b1[1] else 'Concrete'
                    if 'Grass' in (a0[1], a1[1], b0[1], b1[1]) or 'Bank' in (a0[1], a1[1], b0[1], b1[1]):
                        mat = next(x for x in (a0[1], a1[1], b0[1], b1[1]) if x != 'Concrete')
                _face_to(mb, [a0[0], a1[0], b1[0], b0[0]], mat, mid, toward=False)
            if bank is not None:
                out, down, bmat = bank
                for k, sg in ((1, 1.0), (m - 2, -1.0)):
                    A, B = orings[i][k][0], orings[i + 1][k][0]
                    # out may be a function (station index, side): the room there is
                    oa = out(i, sg) if callable(out) else out
                    ob = out(i + 1, sg) if callable(out) else out
                    if max(oa, ob) < 0.5:
                        continue
                    full = out(None, sg) if callable(out) else out
                    qa = xf(ss[i], (uL[i] + TUN_SHELL if sg > 0 else uR[i] - TUN_SHELL) + sg * oa, 0.0)
                    qb = xf(ss[i + 1], (uL[i + 1] + TUN_SHELL if sg > 0 else uR[i + 1] - TUN_SHELL) + sg * ob, 0.0)
                    _face_to(mb, [A, B, (qb[0], qb[1], B[2] - down * ob / full), (qa[0], qa[1], A[2] - down * oa / full)], bmat,
                             (mid[0], mid[1], mid[2] - 50.0), toward=False)
    for end, i in ((0, 0), (1, n - 1)):
        if not caps[end]:
            continue
        out = xf(ss[i] + (-5.0 if end == 0 else 5.0), (uL[i] + uR[i]) / 2.0, 1.5)
        inner, outer = rings[i], [p for p, _m in orings[i]]
        _face_to(mb, [outer[0], (inner[0][0], inner[0][1], outer[0][2]), inner[0], inner[1], outer[1]], 'Concrete', out)
        for k in range(1, len(inner) - 2):
            _face_to(mb, [inner[k], inner[k + 1], outer[k + 1], outer[k]], 'Concrete', out)
        _face_to(mb, [outer[-1], outer[-2], inner[-2], inner[-1], (inner[-1][0], inner[-1][1], outer[-1][2])], 'Concrete', out)


def tunnel_portal(mb, xf, s, uL, uR, facing):
    """Portal wall at station s around the tube's mouth. facing = -1: the
    open road lies towards smaller s, +1: towards larger s. The wall stands
    from 1 m under the road to TUN_HEAD over the vault's outside, TUN_WING
    wide beside the tube."""
    pts, _m = tunnel_profile(uL, uR)
    top = TUN_WALL_H + tunnel_rise(uL, uR) + TUN_SHELL + TUN_HEAD
    lo = -1.0
    wl, wr = uL + TUN_WING, uR - TUN_WING
    sb = s - facing * TUN_PORTAL_T
    front = xf(s + facing * 5.0, (uL + uR) / 2.0, 2.0)
    back = xf(sb - facing * 5.0, (uL + uR) / 2.0, 2.0)
    for st, tgt in ((s, front), (sb, back)):
        q = lambda u, v, st=st: xf(st, u, v)
        _face_to(mb, [q(wl, lo), q(uL, lo), q(uL, TUN_WALL_H), q(uL, top), q(wl, top)], 'Concrete', tgt)
        _face_to(mb, [q(wr, lo), q(uR, lo), q(uR, TUN_WALL_H), q(uR, top), q(wr, top)], 'Concrete', tgt)
        for (u0, v0), (u1, v1) in zip(pts[1:-1], pts[2:-1]):
            _face_to(mb, [q(u0, v0), q(u1, v1), q(u1, top), q(u0, top)], 'Concrete', tgt)
    up = xf((s + sb) / 2.0, (uL + uR) / 2.0, top + 5.0)
    _face_to(mb, [xf(s, wl, top), xf(s, wr, top), xf(sb, wr, top), xf(sb, wl, top)], 'Concrete', up)
    for w, side in ((wl, 1.0), (wr, -1.0)):
        _face_to(mb, [xf(s, w, lo), xf(sb, w, lo), xf(sb, w, top), xf(s, w, top)], 'Concrete',
                 xf((s + sb) / 2.0, w + side * 5.0, 2.0))
    return top


# ---------------- furniture ----------------
def guardrail(mb, pts, post_every=4.0, post_segs=6):
    """Steel guardrail along 3D points lying on the surface: a beam at
    0.50-0.80 m and posts that end inside it."""
    pts = [tuple(float(c) for c in p) for p in pts]
    if len(pts) < 2:
        return
    mb.sweep(pts, [(-0.07, 0.50), (0.07, 0.50), (0.07, 0.80), (-0.07, 0.80)],
             'Metal')
    cum = [0.0]
    for a, b in zip(pts, pts[1:]):
        cum.append(cum[-1] + math.dist(a, b))
    n = max(1, int(round(cum[-1] / post_every)))
    for k in range(n):
        s = cum[-1] * (k + 0.5) / n
        i = max(1, min(bisect.bisect_left(cum, s), len(pts) - 1))
        f = (s - cum[i - 1]) / max(1e-9, cum[i] - cum[i - 1])
        p = [pts[i - 1][j] + (pts[i][j] - pts[i - 1][j]) * f for j in range(3)]
        mb.cyl(p[0], p[1], p[2] - 0.05, p[2] + 0.70, 0.045, 'MetalDark',
               segs=post_segs, top=False)


def rail_along(mb, xf, ss, u):
    guardrail(mb, [xf(s, u, 0.0) for s in ss])
