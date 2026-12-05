#!/usr/bin/env python3
"""Parametric European road kit for ProvPilot (Godot 4 / flight sim).

Builds a modular road kit inside Blender. Every element is ONE mesh object
with several material slots, named ``RW_<Type>`` (Godot-friendly), drawn in
metres to Swiss/European practice (docs/ROAD_BLOCKS.md norms):
lane 3.75 m, hard shoulder 2.5 m, verge 0.5 m, paint width 0.15 m,
dash 6 m every 12 m, overpass clearance 5.6 m (docs/ROAD_PARTS.md).

Elements
  straights   urban / country / motorway 2x2 / motorway-on-bridge
  curves      90 deg urban / country / motorway
  junctions   4-way + T, urban and country (with kerbs, sidewalks, paint)
  roundabout  S / M / L (island, ring, flared legs, yield teeth)
  motorway    overpass, loop ramp, directional (flyover) ramp,
              entry (acceleration) and exit (deceleration) ramps
  props       zebra crossing, street light, guardrail, TWC barrier, pier

Conventions
  - 1 BU = 1 m (metric scene). Road surface top at Z = 0; slabs go down.
    Markings are thin solids ~6 mm above the surface.
  - Straight elements run along +X, centred on the origin.
  - Curves/junctions are centred on the origin with ports on the axes.
  - Outputs next to this script's OUT_DIR: RoadKit_EU.blend and glb/*.glb.

Run headless:  blender --background --python generate_roadkit.py
Run in the GUI (blender-mcp): set OUT_DIR_OVERRIDE then exec this file.
"""
import bpy, bmesh, math, os, sys
from mathutils import Vector, Matrix

# Output directory: override for in-session runs, else next to this script.
OUT_DIR = (globals().get('OUT_DIR_OVERRIDE')
           or os.environ.get('ROADKIT_OUT')
           or (os.path.dirname(os.path.abspath(__file__))
               if '__file__' in globals()
               else os.path.join(os.getcwd(), 'scenery', 'roads',
                                 'roadkit_eu')))
GLB_DIR = os.path.join(OUT_DIR, 'glb')
BLEND_PATH = os.path.join(OUT_DIR, 'RoadKit_EU.blend')

# ---------------- dimensions (metres, Swiss/European practice) ----------------
T = 0.10                  # asphalt slab thickness
MZ, MT = 0.006, 0.010     # marking base z / thickness
LW = 0.15                 # painted line width
DASH_H, GAP_H = 6.0, 6.0  # motorway lane line: 6 m every 12 m
DASH_C, GAP_C = 6.0, 6.0  # country centre dash
DASH_U, GAP_U = 2.0, 4.0  # urban centre dash

# urban / residential: 2 x 3.0 m lanes, sidewalks, grass verges
URB_LANE = 3.0
URB_W = 2 * URB_LANE              # 6.0 carriageway
URB_SW, URB_SH = 1.8, 0.12        # sidewalk width / height
URB_VW = 2.0                      # grass verge width

# country / rural: 2 x 3.25 m lanes, verges
CUN_LANE = 3.25
CUN_W = 2 * CUN_LANE              # 6.5 carriageway
CUN_VW = 2.5                      # verge width

# motorway 2x2 (Swiss reference carriageway W_REF = 11.0 m per direction)
HWY_LANE, HWY_SH, HWY_VERGE = 3.75, 2.5, 0.5
HWY_MED = 2.5                                   # median width
HWY_CARW = 2 * HWY_LANE + HWY_SH + 2 * HWY_VERGE  # 11.0 one direction
HWY_HALF = HWY_CARW + HWY_MED / 2                 # 12.25 -> 24.5 total
DECK_CLEAR = 5.6          # overpass clearance (docs/ROAD_PARTS.md)
DECK_DEPTH = 1.1          # structural deck depth
DECK_Z = DECK_CLEAR + DECK_DEPTH   # 6.7 upper road surface
RAMP_W = 5.0              # ramp carriageway width

# ramps / junctions (docs/ROAD_BLOCKS.md)
ACC, DEC, TAPER, NOSE = 200.0, 150.0, 75.0, 30.0

MAT_DEFS = {
    'Asphalt':      ((0.045, 0.045, 0.050, 1), 0.95, 0.0),
    'Concrete':     ((0.42, 0.42, 0.40, 1), 0.90, 0.0),
    'ConcreteDark': ((0.28, 0.28, 0.27, 1), 0.90, 0.0),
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
    'SignalBody':   ((0.10, 0.10, 0.11, 1), 0.60, 0.0),
}
# Materials that emit light (set emission strength in get_mat).
EMISSIVE = {'LampGlow', 'LightRed', 'LightAmber', 'LightGreen'}


def get_mat(name):
    m = bpy.data.materials.get(name)
    if m is None:
        m = bpy.data.materials.new(name)
    m.use_nodes = True
    bsdf = m.node_tree.nodes.get('Principled BSDF')
    if bsdf:
        col, rough, metal = MAT_DEFS[name]
        bsdf.inputs['Base Color'].default_value = col
        bsdf.inputs['Roughness'].default_value = rough
        bsdf.inputs['Metallic'].default_value = metal
        if name in EMISSIVE:
            bsdf.inputs['Emission Color'].default_value = col
            bsdf.inputs['Emission Strength'].default_value = 4.0
    return m


# ---------------- mesh builder ----------------
class MB:
    """Accumulates bmesh geometry with per-face material slots."""

    def __init__(self):
        self.bm = bmesh.new()
        self.mats = []

    def mi(self, name):
        if name not in self.mats:
            self.mats.append(name)
        return self.mats.index(name)

    def _stamp(self, before, mat):
        idx = self.mi(mat)
        for f in self.bm.faces:
            if f not in before:
                f.material_index = idx

    def face(self, verts, mat):
        bv = [v if not isinstance(v, tuple) else self.bm.verts.new(v)
              for v in verts]
        f = self.bm.faces.new(bv)
        f.material_index = self.mi(mat)
        return f

    def box(self, cx, cy, z0, z1, sx, sy, mat):
        before = set(self.bm.faces)
        M = (Matrix.Translation((cx, cy, (z0 + z1) / 2.0))
             @ Matrix.Diagonal((sx, sy, z1 - z0, 1.0)))
        bmesh.ops.create_cube(self.bm, size=1.0, matrix=M)
        self._stamp(before, mat)

    def cyl(self, cx, cy, z0, z1, r, mat, segs=24):
        before = set(self.bm.faces)
        M = Matrix.Translation((cx, cy, (z0 + z1) / 2.0))
        bmesh.ops.create_cone(self.bm, cap_ends=True, cap_tris=False,
                              segments=segs, radius1=r, radius2=r,
                              depth=z1 - z0, matrix=M)
        self._stamp(before, mat)

    def poly_slab(self, pts, z0, z1, mat):
        """Closed slab from a 2D polygon (list of (x, y)), any winding."""
        top = [self.bm.verts.new((x, y, z1)) for x, y in pts]
        bot = [self.bm.verts.new((x, y, z0)) for x, y in pts]
        self.face(top, mat)
        self.face(list(reversed(bot)), mat)
        n = len(pts)
        for i in range(n):
            j = (i + 1) % n
            self.face([top[i], top[j], bot[j], bot[i]], mat)

    def annulus(self, z0, z1, r_in, r_out, mat, segs=64):
        """Closed ring slab (roundabout carriageway)."""
        to, ti, bo, bi = [], [], [], []
        for i in range(segs):
            a = 2 * math.pi * i / segs
            c, s = math.cos(a), math.sin(a)
            to.append(self.bm.verts.new((r_out * c, r_out * s, z1)))
            ti.append(self.bm.verts.new((r_in * c, r_in * s, z1)))
            bo.append(self.bm.verts.new((r_out * c, r_out * s, z0)))
            bi.append(self.bm.verts.new((r_in * c, r_in * s, z0)))
        for i in range(segs):
            j = (i + 1) % segs
            self.face([to[i], to[j], ti[j], ti[i]], mat)
            self.face([bo[i], bi[i], bi[j], bo[j]], mat)
            self.face([to[i], bo[i], bo[j], to[j]], mat)
            self.face([ti[i], ti[j], bi[j], bi[i]], mat)

    def finish(self, name, col):
        bmesh.ops.recalc_face_normals(self.bm, faces=self.bm.faces[:])
        me = bpy.data.meshes.new(name)
        self.bm.to_mesh(me)
        self.bm.free()
        for mn in self.mats:
            me.materials.append(get_mat(mn))
        ob = bpy.data.objects.new(name, me)
        col.objects.link(ob)
        return ob


def sweep(mb, path, profile, mat):
    """Sweep a closed 2D profile (u=lateral, v=height) along a 3D path.

    path: list of Vector (centreline, z included). profile: list of (u, v),
    closed polygon. Produces a capped solid; normals fixed by recalc later.
    """
    bm = mb.bm
    n, m = len(path), len(profile)
    rings = []
    for i, p in enumerate(path):
        if i == 0:
            t = path[1] - path[0]
        elif i == n - 1:
            t = path[-1] - path[-2]
        else:
            t = path[i + 1] - path[i - 1]
        t = Vector((t.x, t.y, 0.0))
        if t.length < 1e-9:
            t = Vector((1.0, 0.0, 0.0))
        t.normalize()
        nr = Vector((-t.y, t.x, 0.0))
        ring = [bm.verts.new((p.x + nr.x * u, p.y + nr.y * u, p.z + v))
                for u, v in profile]
        rings.append(ring)
    for i in range(n - 1):
        for k in range(m):
            k2 = (k + 1) % m
            mb.face([rings[i][k], rings[i][k2], rings[i + 1][k2],
                     rings[i + 1][k]], mat)
    mb.face(list(reversed(rings[0])), mat)
    mb.face(rings[-1], mat)


def rect_profile(u0, u1, v0, v1):
    return [(u0, v0), (u1, v0), (u1, v1), (u0, v1)]


def arc_path(cx, cy, z, r, a0_deg, a1_deg, step_deg=5.0):
    """Polyline of an arc in the XY plane at height z."""
    n = max(2, int(abs(a1_deg - a0_deg) / step_deg) + 1)
    pts = []
    for i in range(n + 1):
        a = math.radians(a0_deg + (a1_deg - a0_deg) * i / n)
        pts.append(Vector((cx + r * math.cos(a), cy + r * math.sin(a), z)))
    return pts


def helix_path(cx, cy, r, a0_deg, a1_deg, z0, z1, step_deg=5.0):
    """Helix (ramp) path: angle sweep with linear rise."""
    n = max(2, int(abs(a1_deg - a0_deg) / step_deg))
    pts = []
    for i in range(n + 1):
        f = i / n
        a = math.radians(a0_deg + (a1_deg - a0_deg) * f)
        pts.append(Vector((cx + r * math.cos(a), cy + r * math.sin(a),
                           z0 + (z1 - z0) * f)))
    return pts


def bezier_path(p0, p1, p2, p3, n=32):
    """Cubic Bezier sampled to n+1 points (3D)."""
    pts = []
    for i in range(n + 1):
        t = i / n
        it = 1 - t
        pts.append(Vector(p0 * it**3 + p1 * 3 * it**2 * t
                          + p2 * 3 * it * t**2 + p3 * t**3))
    return pts


def path_cum(path):
    cum, d = [0.0], 0.0
    for i in range(1, len(path)):
        d += (path[i] - path[i - 1]).length
        cum.append(d)
    return cum


def point_at(path, cum, s):
    s = max(0.0, min(s, cum[-1]))
    for i in range(1, len(cum)):
        if cum[i] >= s:
            f = (s - cum[i - 1]) / max(1e-9, cum[i] - cum[i - 1])
            return path[i - 1].lerp(path[i], f)
    return path[-1].copy()


def dash_paths(path, dash, gap):
    """Split a polyline into dash sub-polylines covering [0, dash] runs."""
    cum = path_cum(path)
    total = cum[-1]
    out, s = [], 0.0
    while s < total - 1e-6:
        e = min(s + dash, total)
        pts = [point_at(path, cum, s)]
        for i in range(1, len(path)):
            if s < cum[i] < e:
                pts.append(path[i].copy())
        pts.append(point_at(path, cum, e))
        out.append(pts)
        s = e + gap
    return out


# ---------------- marking & cross-section helpers ----------------
def mark_strip(mb, path, u_off, width, mat='MarkWhite', z0=MZ, z1=MZ + MT):
    """Solid line at lateral offset u_off along a path."""
    sweep(mb, path, rect_profile(u_off - width / 2, u_off + width / 2, z0, z1),
          mat)


def mark_dashes(mb, path, u_off, width, dash, gap, mat='MarkWhite',
                z0=MZ, z1=MZ + MT):
    for sub in dash_paths(path, dash, gap):
        sweep(mb, sub, rect_profile(u_off - width / 2, u_off + width / 2,
                                    z0, z1), mat)


def guardrail(mb, path, u_off, z_base=0.0, post_every=5.0):
    """Metal guardrail: W-beam approximated by a rail box + posts.

    The rail is swept along `path` (so it follows any rise); posts are
    placed at each path point's own height.
    """
    sweep(mb, path, rect_profile(u_off - 0.07, u_off + 0.07,
                                 z_base + 0.50, z_base + 0.80), 'Metal')
    cum = path_cum(path)
    total = cum[-1]
    s = 1.0
    while s < total - 0.5:
        p = point_at(path, cum, s)
        mb.box(p.x, p.y, p.z + z_base - 0.05, p.z + z_base + 0.72,
               0.12, 0.12, 'MetalDark')
        s += post_every


def straight_path(length, z=0.0):
    """2-point centreline along +X, centred on the origin."""
    hx = length / 2.0
    return [Vector((-hx, 0, z)), Vector((hx, 0, z))]


def section_hwy(mb, path, rails=True, markings=True):
    """Motorway 2x2 swept along `path` (the path carries any elevation;
    profiles are relative to it). Median barrier; each direction 11.0 m
    (2 x 3.75 lanes + 2.5 shoulder + 0.5 verge); total width 24.5 m."""
    sweep(mb, path, rect_profile(-HWY_HALF, HWY_HALF, -T, 0.0), 'Asphalt')
    sweep(mb, path, rect_profile(-HWY_MED * 0.1, HWY_MED * 0.1,
                                 -0.02, 0.8), 'Concrete')
    if markings:
        for sgn in (1, -1):
            mark_strip(mb, path, sgn * (HWY_HALF - HWY_VERGE), LW)
            u = sgn * (HWY_MED / 2 + HWY_VERGE + HWY_LANE)
            mark_dashes(mb, path, u, LW, DASH_H, GAP_H)
    if rails:
        for sgn in (1, -1):
            guardrail(mb, path, sgn * (HWY_HALF + 0.25))


def section_urban(mb, path, sidewalks=True, centre=True):
    """Residential 2-lane: 6 m carriageway, sidewalks, grass verges."""
    sweep(mb, path, rect_profile(-URB_W / 2, URB_W / 2, -T, 0.0), 'Asphalt')
    if sidewalks:
        for sgn in (1, -1):
            a, b = sorted((sgn * URB_W / 2, sgn * (URB_W / 2 + URB_SW)))
            sweep(mb, path, rect_profile(a, b, -T, URB_SH), 'Sidewalk')
            a, b = sorted((sgn * (URB_W / 2 + URB_SW),
                           sgn * (URB_W / 2 + URB_SW + URB_VW)))
            sweep(mb, path, rect_profile(a, b, -0.06, 0.0), 'Grass')
    if centre:
        mark_dashes(mb, path, 0.0, LW, DASH_U, GAP_U)


def section_country(mb, path):
    """Rural 2-lane: 6.5 m carriageway, dashed centre, solid edges, verges."""
    sweep(mb, path, rect_profile(-CUN_W / 2, CUN_W / 2, -T, 0.0), 'Asphalt')
    for sgn in (1, -1):
        a, b = sorted((sgn * CUN_W / 2, sgn * (CUN_W / 2 + CUN_VW)))
        sweep(mb, path, rect_profile(a, b, -0.06, 0.0), 'Grass')
        mark_strip(mb, path, sgn * (CUN_W / 2 - 0.25), LW)
    mark_dashes(mb, path, 0.0, LW, DASH_C, GAP_C)


# ---------------- collection management ----------------
def get_col(name):
    col = bpy.data.collections.get(name)
    if col is None:
        col = bpy.data.collections.new(name)
        bpy.context.scene.collection.children.link(col)
    return col


def wipe(name):
    """Remove a collection and its objects (idempotent rebuilds)."""
    col = bpy.data.collections.get(name)
    if col is None:
        return
    for ob in list(col.objects):
        bpy.data.objects.remove(ob, do_unlink=True)
    bpy.data.collections.remove(col)


# ---------------- straight elements (along +X, centred, 50 m) ----------------
STRAIGHT_L = 50.0


def build_straight_urban(col):
    mb = MB()
    section_urban(mb, straight_path(STRAIGHT_L))
    return mb.finish('RW_Straight_Urban', col)


def build_straight_country(col):
    mb = MB()
    section_country(mb, straight_path(STRAIGHT_L))
    return mb.finish('RW_Straight_Country', col)


def build_straight_motorway(col):
    mb = MB()
    section_hwy(mb, straight_path(STRAIGHT_L))
    return mb.finish('RW_Straight_Motorway', col)


def build_straight_motorway_bridge(col):
    """Motorway on a concrete deck with parapets and end abutments.
    Runs along +X like the other straights."""
    L = STRAIGHT_L
    mb = MB()
    deck_w = 2 * HWY_HALF + 1.6
    soffit = DECK_Z - T - DECK_DEPTH
    mb.box(0, 0, soffit, DECK_Z - T, L, deck_w, 'Concrete')
    section_hwy(mb, straight_path(L, z=DECK_Z))
    for sgn in (1, -1):
        u = sgn * (HWY_HALF + 0.55)
        mb.box(0, u, soffit, DECK_Z + 0.9, L, 0.4, 'Concrete')
    for sgn in (1, -1):
        x = sgn * (L / 2 - 1.5)
        mb.box(x, 0, 0, soffit, 1.2, deck_w, 'ConcreteDark')
    return mb.finish('RW_Straight_Motorway_Bridge', col)


# ---------------- curve elements (90 deg left turn) ----------------
# Arc centre (0, R): entry port at the origin heading +X, exit port at
# (R, R) heading +Y. Straights butt onto the ports.
def _curve_path(radius):
    return arc_path(0.0, radius, 0.0, radius, -90.0, 0.0, step_deg=4.0)


def build_curve_urban(col):
    mb = MB()
    section_urban(mb, _curve_path(20.0))
    return mb.finish('RW_Curve_Urban', col)


def build_curve_country(col):
    mb = MB()
    section_country(mb, _curve_path(30.0))
    return mb.finish('RW_Curve_Country', col)


def build_curve_motorway(col):
    mb = MB()
    section_hwy(mb, _curve_path(75.0))
    return mb.finish('RW_Curve_Motorway', col)


# ---------------- polygon helpers (junctions) ----------------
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


def _out_normal(a, b):
    """Outward normal of edge a->b for a CCW polygon."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    l = math.hypot(dx, dy) or 1.0
    return (dy / l, -dx / l)


def _line_isect(p, r, q, s):
    """Intersection of line p+t*r with line q+u*s (2-tuple math)."""
    denom = r[0] * s[1] - r[1] * s[0]
    if abs(denom) < 1e-12:
        return None
    t = ((q[0] - p[0]) * s[1] - (q[1] - p[1]) * s[0]) / denom
    return (p[0] + t * r[0], p[1] + t * r[1])


def offset_poly(pts, d):
    """Miter-offset a simple CCW polygon by d (outward if d > 0, inward if
    d < 0). Vertex-for-vertex correspondence with the input is preserved, so
    the result can be bridged against the input to form a band."""
    pts = ensure_ccw(pts)
    n = len(pts)
    out = []
    for i in range(n):
        p0, p1, p2 = pts[(i - 1) % n], pts[i], pts[(i + 1) % n]
        n_in = _out_normal(p0, p1)
        n_out = _out_normal(p1, p2)
        a = (p0[0] + n_in[0] * d, p0[1] + n_in[1] * d)
        b = (p1[0] + n_in[0] * d, p1[1] + n_in[1] * d)
        c = (p1[0] + n_out[0] * d, p1[1] + n_out[1] * d)
        e = (p2[0] + n_out[0] * d, p2[1] + n_out[1] * d)
        q = _line_isect(a, (b[0] - a[0], b[1] - a[1]), c,
                        (e[0] - c[0], e[1] - c[1]))
        out.append(q if q else (p1[0] + n_out[0] * d, p1[1] + n_out[1] * d))
    return out


def band(mb, inner, width, z0, z1, mat):
    """Closed ring solid between `inner` and offset_poly(inner, width)."""
    inner = ensure_ccw(inner)
    outer = offset_poly(inner, width)
    n = len(inner)
    for i in range(n):
        j = (i + 1) % n
        ip0, ip1 = inner[i], inner[j]
        op0, op1 = outer[i], outer[j]
        mb.face([(ip0[0], ip0[1], z1), (ip1[0], ip1[1], z1),
                 (op1[0], op1[1], z1), (op0[0], op0[1], z1)], mat)
        mb.face([(ip0[0], ip0[1], z0), (op0[0], op0[1], z0),
                 (op1[0], op1[1], z0), (ip1[0], ip1[1], z0)], mat)
        mb.face([(op0[0], op0[1], z0), (op1[0], op1[1], z0),
                 (op1[0], op1[1], z1), (op0[0], op0[1], z1)], mat)
        mb.face([(ip0[0], ip0[1], z0), (ip0[0], ip0[1], z1),
                 (ip1[0], ip1[1], z1), (ip1[0], ip1[1], z0)], mat)


# ---------------- junction elements ----------------
# Zebra stripes: standard European zebra = bars perpendicular to vehicle
# travel (spanning the carriageway), repeated along the road. Flip
# ZEBRA_ACROSS to False for the "parallel/ladder" alternative.
ZEBRA_ACROSS = True
ZEBRA_STRIPE_W = 0.4     # stripe width along travel
ZEBRA_PITCH = 1.0        # stripe repeat along travel


def cross_poly(W, L):
    h = W / 2.0
    return [(L, h), (h, h), (h, L), (-h, L), (-h, h), (-L, h),
            (-L, -h), (-h, -h), (-h, -L), (h, -L), (h, -h), (L, -h)]


def t_poly(W, L):
    h = W / 2.0
    return [(L, -h), (L, h), (h, h), (h, L), (-h, L), (-h, h),
            (-L, h), (-L, -h)]


CROSS_LEGS = [(1, 0), (-1, 0), (0, 1), (0, -1)]
T_LEGS = [(1, 0), (-1, 0), (0, 1)]


def _leg_strips(mb, u, W, L, urban):
    """Sidewalk + verge (urban) or verge (country) boxes along one leg,
    stopping at the leg end so the port stays open."""
    dx, dy = u
    px, py = -dy, dx
    h = W / 2.0
    s0, s1 = h, L
    length = s1 - s0
    cmid = (s0 + s1) / 2.0
    along_x = abs(dx) > 0.5

    def place(lat_c, z0, z1, thick, mat):
        cx = cmid * dx + lat_c * px
        cy = cmid * dy + lat_c * py
        sx = length if along_x else thick
        sy = thick if along_x else length
        mb.box(cx, cy, z0, z1, sx, sy, mat)

    for sgn in (1, -1):
        if urban:
            place(sgn * (h + URB_SW / 2), -T, URB_SH, URB_SW, 'Sidewalk')
            place(sgn * (h + URB_SW + URB_VW / 2), -0.06, 0.0, URB_VW, 'Grass')
        else:
            place(sgn * (h + CUN_VW / 2), -0.06, 0.0, CUN_VW, 'Grass')


def _zebra(mb, u, h):
    dx, dy = u
    along_x = abs(dx) > 0.5
    s0, s1 = h + 0.5, h + 2.5          # band extent along travel
    depth = (s0 + s1) / 2.0            # band centre along travel
    if ZEBRA_ACROSS:
        # bars span the carriageway, repeated along travel
        s = s0
        while s <= s1 + 1e-6:
            if along_x:
                mb.box(s, 0, MZ, MZ + MT, ZEBRA_STRIPE_W, 2 * h, 'MarkWhite')
            else:
                mb.box(0, s, MZ, MZ + MT, 2 * h, ZEBRA_STRIPE_W, 'MarkWhite')
            s += ZEBRA_PITCH
    else:
        # bars run along travel, repeated across the carriageway
        lat = -h + 0.5
        while lat <= h - 0.5 + 1e-6:
            if along_x:
                mb.box(depth, lat, MZ, MZ + MT, s1 - s0, ZEBRA_STRIPE_W,
                       'MarkWhite')
            else:
                mb.box(lat, depth, MZ, MZ + MT, ZEBRA_STRIPE_W, s1 - s0,
                       'MarkWhite')
            lat += ZEBRA_PITCH


def _stop_line(mb, u, h):
    """Solid bar across the inbound (right-hand-traffic) half of the leg."""
    dx, dy = u
    px, py = -dy, dx
    s = h + 4.0
    lat_c = (0.2 + h) / 2.0
    cx = s * dx + lat_c * px
    cy = s * dy + lat_c * py
    span = h - 0.2
    if abs(dx) > 0.5:
        mb.box(cx, cy, MZ, MZ + MT, 0.4, span, 'MarkWhite')
    else:
        mb.box(cx, cy, MZ, MZ + MT, span, 0.4, 'MarkWhite')


def _build_junction(col, name, poly, W, L, legs, urban):
    mb = MB()
    mb.poly_slab(offset_poly(poly, -0.02), -T, 0.0, 'Asphalt')
    for u in legs:
        _leg_strips(mb, u, W, L, urban)
        h = W / 2.0
        dx, dy = u
        s_from = h + (5.0 if urban else 1.0)
        path = [Vector((s_from * dx, s_from * dy, 0)),
                Vector(((L - 0.5) * dx, (L - 0.5) * dy, 0))]
        d, g = (DASH_U, GAP_U) if urban else (DASH_C, GAP_C)
        mark_dashes(mb, path, 0.0, LW, d, g, z0=MZ, z1=MZ + MT)
        if urban:
            _zebra(mb, u, h)
            _stop_line(mb, u, h)
    return mb.finish(name, col)


def build_cross_urban(col):
    return _build_junction(col, 'RW_Cross_Urban', cross_poly(URB_W, 25.0),
                           URB_W, 25.0, CROSS_LEGS, True)


def build_cross_country(col):
    return _build_junction(col, 'RW_Cross_Country', cross_poly(CUN_W, 25.0),
                           CUN_W, 25.0, CROSS_LEGS, False)


def build_t_urban(col):
    return _build_junction(col, 'RW_T_Urban', t_poly(URB_W, 25.0),
                           URB_W, 25.0, T_LEGS, True)


def build_t_country(col):
    return _build_junction(col, 'RW_T_Country', t_poly(CUN_W, 25.0),
                           CUN_W, 25.0, T_LEGS, False)


# ---------------- roundabouts ----------------
def _yield_teeth(mb, dx, dy, r_out, lw):
    """Row of give-way triangles at a leg entry, apex pointing inward."""
    px, py = -dy, dx
    r_e = r_out + 0.6
    span = lw - 1.0
    n = max(2, int(span / 0.6))
    z = 0.003 + MZ
    for k in range(n):
        lat = -span / 2 + span * (k + 0.5) / n
        apex = ((r_e - 0.6) * dx + lat * px, (r_e - 0.6) * dy + lat * py, z)
        bl = ((r_e + 0.2) * dx + (lat - 0.25) * px,
              (r_e + 0.2) * dy + (lat - 0.25) * py, z)
        br = ((r_e + 0.2) * dx + (lat + 0.25) * px,
              (r_e + 0.2) * dy + (lat + 0.25) * py, z)
        mb.face([apex, bl, br], 'MarkWhite')


def _build_roundabout(col, name, ir, rw, lw, ll):
    mb = MB()
    r_out = ir + rw
    # island: concrete curb ring + grass core
    mb.annulus(-T, 0.15, ir - 0.3, ir, 'Concrete', segs=64)
    mb.cyl(0, 0, -T, 0.15, ir - 0.3, 'Grass', segs=48)
    # ring carriageway
    mb.annulus(-T, 0.0, ir, r_out, 'Asphalt', segs=64)
    # four legs (axis-aligned), raised 3 mm over the ring to avoid z-fighting
    radmid = r_out + (ll - 1.0) / 2.0
    length = ll + 1.0
    for ang in (0, 90, 180, 270):
        a = math.radians(ang)
        dx, dy = math.cos(a), math.sin(a)
        along_x = abs(dx) > 0.5
        sx = length if along_x else lw
        sy = lw if along_x else length
        mb.box(radmid * dx, radmid * dy, -T + 0.003, 0.003, sx, sy, 'Asphalt')
        s0, s1 = r_out + 1.0, r_out + ll - 0.5
        path = [Vector((s0 * dx, s0 * dy, 0)), Vector((s1 * dx, s1 * dy, 0))]
        mark_dashes(mb, path, 0.0, LW, DASH_C, GAP_C,
                    z0=0.003 + MZ, z1=0.003 + MZ + MT)
        _yield_teeth(mb, dx, dy, r_out, lw)
    return mb.finish(name, col)


def build_roundabout_s(col):
    return _build_roundabout(col, 'RW_Roundabout_S', 7.0, 7.5, 6.0, 20.0)


def build_roundabout_m(col):
    return _build_roundabout(col, 'RW_Roundabout_M', 13.0, 9.0, 7.0, 25.0)


def build_roundabout_l(col):
    return _build_roundabout(col, 'RW_Roundabout_L', 21.0, 11.0, 8.0, 30.0)


# ---------------- multi-level motorway ----------------
def _ramp_piers(mb, path, min_z=1.2, every=8):
    for i in range(0, len(path), every):
        p = path[i]
        if p.z > min_z:
            mb.box(p.x, p.y, 0.0, p.z - T, 1.6, 1.6, 'ConcreteDark')


def build_overpass(col):
    """Motorway (upper, along +Y) crossing a country road (lower, along +X)."""
    mb = MB()
    L = 50.0                       # lower road length
    hl = 25.0                      # upper deck half-length
    deck_w = 2 * HWY_HALF + 1.6
    soffit = DECK_Z - T - DECK_DEPTH
    section_country(mb, straight_path(L, 0.0))
    mb.box(0, 0, soffit, DECK_Z - T, deck_w, 2 * hl, 'Concrete')
    section_hwy(mb, [Vector((0, -hl, DECK_Z)), Vector((0, hl, DECK_Z))],
                rails=False)
    for sgn in (1, -1):
        mb.box(sgn * (HWY_HALF + 0.55), 0, soffit, DECK_Z + 0.9, 0.4, 2 * hl,
               'Concrete')
    for ys in (1, -1):
        mb.box(0, ys * 8.0, soffit - 1.0, soffit, deck_w, 1.5, 'Concrete')
        for xs in (1, -1):
            mb.box(xs * 8.0, ys * 8.0, 0.0, soffit - 1.0, 1.5, 1.5,
                   'ConcreteDark')
    return mb.finish('RW_Overpass_Motorway', col)


def build_ramp_loop(col):
    """270 deg loop ramp (helix) rising from ground to deck level."""
    mb = MB()
    R = 25.0
    path = helix_path(0, 0, R, 0, 270, 0.0, DECK_Z, step_deg=6.0)
    sweep(mb, path, rect_profile(-RAMP_W / 2, RAMP_W / 2, -T, 0.0), 'Asphalt')
    for sgn in (1, -1):
        guardrail(mb, path, sgn * (RAMP_W / 2 + 0.15))
    _ramp_piers(mb, path)
    return mb.finish('RW_Ramp_Loop', col)


def build_ramp_flyover(col):
    """Directional (flyover) ramp: sweeping curve rising ground -> deck."""
    mb = MB()
    path = bezier_path(Vector((0, 0, 0)), Vector((50, 0, 2.0)),
                       Vector((90, 30, 4.5)), Vector((100, 80, DECK_Z)), n=40)
    sweep(mb, path, rect_profile(-RAMP_W / 2, RAMP_W / 2, -T, 0.0), 'Asphalt')
    for sgn in (1, -1):
        guardrail(mb, path, sgn * (RAMP_W / 2 + 0.15))
    _ramp_piers(mb, path)
    return mb.finish('RW_Ramp_Flyover', col)


# ---------------- entry / exit ramps (single-direction motorway) ----------
def _add_lane(mb, x0, x1, taper_from, taper_to, lane_w):
    """Acceleration/deceleration lane added on the right (+y) of a single
    carriageway of half-width h, from x0..x1. The lane's outer edge tapers
    from the carriageway edge at `taper_from` out to full width at
    `taper_to`, then runs parallel to x1."""
    h = HWY_CARW / 2.0
    mb.box((x0 + x1) / 2, 0, -T, 0, x1 - x0, HWY_CARW, 'Asphalt')
    mb.poly_slab([(taper_from, h), (taper_to, h + lane_w),
                  (x1, h + lane_w), (x1, h)], -T, 0.0, 'Asphalt')
    # taper line, lane outer edge line, dashed separation
    mark_strip(mb, [Vector((taper_from, h, 0)), Vector((taper_to, h + lane_w, 0))],
               0.0, LW)
    mark_strip(mb, [Vector((taper_to, h + lane_w, 0)), Vector((x1, h + lane_w, 0))],
               0.0, LW)
    mark_dashes(mb, [Vector((taper_to, h, 0)), Vector((x1, h, 0))], 0.0, LW,
                DASH_H, GAP_H)
    # median barrier on the left edge
    mb.box((x0 + x1) / 2, -h - 0.25, -0.02, 0.8, x1 - x0, 0.5, 'Concrete')


def build_ramp_entry(col):
    """On-ramp acceleration lane alongside a single-direction motorway."""
    mb = MB()
    _add_lane(mb, -100.0, 100.0, -70.0, -30.0, 3.75)
    return mb.finish('RW_Ramp_Entry', col)


def build_ramp_exit(col):
    """Off-ramp deceleration lane; painted gore where the exit splits off."""
    mb = MB()
    _add_lane(mb, -100.0, 100.0, -100.0, -60.0, 3.75)
    h = HWY_CARW / 2.0
    # gore: painted chevron triangle at the downstream split-off nose
    mb.face([(100.0, h, MZ), (100.0, h + 3.75, MZ), (82.0, h + 3.75, MZ)],
            'MarkWhite')
    return mb.finish('RW_Ramp_Exit', col)


# ---------------- props ----------------
def build_streetlight(col):
    mb = MB()
    mb.cyl(0, 0, 0.0, 0.3, 0.35, 'ConcreteDark', segs=12)     # base
    mb.cyl(0, 0, 0.3, 9.0, 0.14, 'MetalDark', segs=12)        # pole
    mb.box(0, 1.4, 8.88, 9.12, 0.12, 2.8, 'MetalDark')        # arm
    mb.box(0, 2.7, 8.72, 8.95, 0.45, 0.9, 'SignalBody')       # head
    mb.box(0, 2.7, 8.66, 8.72, 0.35, 0.7, 'LampGlow')         # lens
    return mb.finish('RW_Streetlight', col)


def build_traffic_light(col):
    mb = MB()
    mb.cyl(0, 0, 0.0, 0.3, 0.30, 'ConcreteDark', segs=12)
    mb.cyl(0, 0, 0.3, 6.0, 0.12, 'MetalDark', segs=12)
    mb.box(0, 2.0, 5.85, 6.05, 0.10, 4.0, 'MetalDark')        # mast arm
    hy = 3.9
    mb.box(0, hy, 4.6, 5.6, 0.35, 0.30, 'SignalBody')         # head
    for zc, mat in ((5.35, 'LightRed'), (5.0, 'LightAmber'),
                    (4.65, 'LightGreen')):
        mb.box(0, hy - 0.16, zc - 0.12, zc + 0.12, 0.20, 0.04, mat)
    return mb.finish('RW_TrafficLight', col)


def build_guardrail_straight(col):
    mb = MB()
    guardrail(mb, straight_path(50.0), 0.0)
    return mb.finish('RW_Guardrail_Straight', col)


def build_barrier_twc(col):
    mb = MB()
    prof = [(-0.40, 0.0), (0.40, 0.0), (0.12, 0.80), (-0.12, 0.80)]
    sweep(mb, straight_path(50.0), prof, 'Concrete')
    return mb.finish('RW_Barrier_TWC', col)


def build_bridge_pier(col):
    mb = MB()
    mb.box(0, 0, 0.0, 5.0, 1.2, 8.0, 'ConcreteDark')          # wall pier
    mb.box(0, 0, 5.0, 5.6, 2.2, 9.0, 'Concrete')              # cap beam
    return mb.finish('RW_Bridge_Pier', col)


def build_zebra(col):
    """20 m urban road with a mid-block zebra crossing."""
    mb = MB()
    section_urban(mb, straight_path(20.0), sidewalks=True, centre=False)
    s = -2.0
    while s <= 2.0 + 1e-6:
        mb.box(s, 0, MZ, MZ + MT, ZEBRA_STRIPE_W, URB_W, 'MarkWhite')
        s += ZEBRA_PITCH
    return mb.finish('RW_Zebra', col)


# ---------------- assembly & export ----------------
BUILDERS = [
    build_straight_urban, build_straight_country, build_straight_motorway,
    build_straight_motorway_bridge,
    build_curve_urban, build_curve_country, build_curve_motorway,
    build_cross_urban, build_cross_country, build_t_urban, build_t_country,
    build_roundabout_s, build_roundabout_m, build_roundabout_l,
    build_overpass, build_ramp_loop, build_ramp_flyover,
    build_ramp_entry, build_ramp_exit,
    build_streetlight, build_traffic_light, build_guardrail_straight,
    build_barrier_twc, build_bridge_pier, build_zebra,
]


def export_glbs(obs):
    """One GLB per element, exported at the origin (local frame)."""
    made = []
    for ob in obs:
        bpy.ops.object.select_all(action='DESELECT')
        ob.select_set(True)
        bpy.context.view_layer.objects.active = ob
        path = os.path.join(GLB_DIR, ob.name + '.glb')
        bpy.ops.export_scene.gltf(filepath=path, use_selection=True,
                                  export_format='GLB', export_apply=True)
        made.append(os.path.basename(path))
    return made


def layout_grid(obs, gap=15.0, max_row=1000.0):
    """Shelf-pack elements side by side (sets object locations) so the
    whole kit is visible without overlapping. Mesh data stays local."""
    x, row_y, row_h = 0.0, 0.0, 0.0
    for ob in obs:
        xs = [v.co.x for v in ob.data.vertices]
        ys = [v.co.y for v in ob.data.vertices]
        w = max(xs) - min(xs)
        h = max(ys) - min(ys)
        cx = (max(xs) + min(xs)) / 2.0
        cy = (max(ys) + min(ys)) / 2.0
        if x > 0.0 and x + w > max_row:
            x, row_y = 0.0, row_y + row_h + gap
            row_h = 0.0
        ob.location = (x + w / 2.0 - cx, row_y + h / 2.0 - cy, 0.0)
        x += w + gap
        row_h = max(row_h, h)


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    os.makedirs(GLB_DIR, exist_ok=True)
    # remove the default startup cube so the kit blend is clean
    cube = bpy.data.objects.get('Cube')
    if cube is not None:
        bpy.data.objects.remove(cube, do_unlink=True)
    wipe('RW_Elements')
    col = get_col('RW_Elements')
    obs = [fn(col) for fn in BUILDERS]
    glbs = export_glbs(obs)
    layout_grid(obs)
    bpy.ops.wm.save_as_mainfile(filepath=BLEND_PATH)
    return {
        'elements': len(obs),
        'names': [ob.name for ob in obs],
        'glb_count': len(glbs),
        'blend': BLEND_PATH,
        'glb_dir': GLB_DIR,
    }


result = main()