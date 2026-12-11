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
  junctions   4-way + T, urban (signalised: stop lines, zebras) and
              country (priority road + give-way teeth on the side legs)
  roundabout  S / M / L (island, apron, flared legs, splitter islands,
              give-way teeth on the entry lane only)
  motorway    overpass, loop ramp, directional (flyover) ramp,
              entry (acceleration) and exit (deceleration) lanes
  props       zebra crossing, street light, guardrail, TWC barrier, pier

How the surfaces are made (no z-fighting by construction)
  A road surface is drawn as a *plan*: 2D polygons in painter's order, each
  with a material and a height (asphalt, paint, kerb, sidewalk, verge ...).
  ``Plan.build`` overlays them with a constrained Delaunay triangulation and
  keeps, for every spot, only the polygon painted last. The result is ONE
  layer: paint is cut into the asphalt (same height, own material), nothing
  lies on top of anything else. Where two neighbouring regions differ in
  height (kerb, barrier, parapet) a vertical wall is generated; the outer
  boundary gets a skirt going down into the terrain, except along ports.
  There are no bottom or hidden faces. Path elements (curves, ramps) are
  drawn straight in (s, u) = (along, left) and bent by a transform.
  ``zfight_report`` measures the result; ``main`` returns it per element.

Conventions
  - 1 BU = 1 m (metric scene). Road surface at Z = 0. Right-hand traffic.
  - Straight elements run along +X, centred on the origin.
  - Curves and ramps start at the origin heading +X and turn left.
  - Junctions and roundabouts are centred on the origin, legs on the axes.
  - Ports (where elements join) share one cross-section per road class, so
    elements butt together without gaps. They are listed in roadkit.json
    and in each object's ``roadkit_ports`` custom property (glTF extras):
    position, heading (deg, CCW from +X, pointing out of the element) and
    section name.
  - UV = plan coordinates in metres (walls: distance, height).
  - Outputs in OUT_DIR: RoadKit_EU.blend, roadkit.json and glb/*.glb.

Run headless:  blender --background --python generate_roadkit.py
Run in the GUI (blender-mcp): set OUT_DIR_OVERRIDE then exec this file.
"""
import bpy, bmesh, importlib, json, math, os, sys
from mathutils.bvhtree import BVHTree

# the shared kit core lives beside this file (KIT_DIR for exec'd runs)
KIT_DIR = (globals().get('KIT_DIR')
           or (os.path.dirname(os.path.abspath(__file__))
               if '__file__' in globals()
               else os.path.join(os.getcwd(), 'scripts', 'road_kit')))
if KIT_DIR not in sys.path:
    sys.path.insert(0, KIT_DIR)
import kit
importlib.reload(kit)
from kit import *          # noqa: F401,F403  dimensions, Plan, sections, lay ...

# Output directory: override for in-session runs, else scenery/roads/roadkit_eu.
OUT_DIR = (globals().get('OUT_DIR_OVERRIDE')
           or os.environ.get('ROADKIT_OUT')
           or os.path.normpath(os.path.join(KIT_DIR, '..', '..', 'scenery',
                                            'roads', 'roadkit_eu')))
GLB_DIR = os.path.join(OUT_DIR, 'glb')
BLEND_PATH = os.path.join(OUT_DIR, 'RoadKit_EU.blend')
MANIFEST_PATH = os.path.join(OUT_DIR, 'roadkit.json')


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
class MB(Sink):
    """Accumulates faces with explicit winding, materials and UVs."""

    def __init__(self):
        self.bm = bmesh.new()
        self.uv = self.bm.loops.layers.uv.new('UVMap')
        self.mats = []

    def mi(self, name):
        if name not in self.mats:
            self.mats.append(name)
        return self.mats.index(name)

    def face(self, pts, mat, uvs=None):
        """One face from 3D points, counter-clockwise seen from outside."""
        try:
            f = self.bm.faces.new([self.bm.verts.new(p) for p in pts])
        except ValueError:
            return None
        f.material_index = self.mi(mat)
        if uvs is None:
            uvs = [(p[0], p[1]) for p in pts]
        for loop, uv in zip(f.loops, uvs):
            loop[self.uv].uv = uv
        return f

    def finish(self, name, col, ports=(), section=None, dissolve=True):
        bm = self.bm
        bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=1e-4)
        bmesh.ops.dissolve_degenerate(bm, dist=1e-5, edges=bm.edges[:])
        if dissolve:
            # flat element: merge the overlay's triangles back into polygons
            bmesh.ops.dissolve_limit(bm, angle_limit=math.radians(0.1),
                                     verts=bm.verts[:], edges=bm.edges[:],
                                     delimit={'MATERIAL'})
        else:
            # bent element: keep the stations, pair triangles into quads
            try:
                bmesh.ops.join_triangles(
                    bm, faces=bm.faces[:], cmp_materials=True,
                    angle_face_threshold=math.radians(3.0),
                    angle_shape_threshold=math.radians(50.0))
            except TypeError:
                pass
        me = bpy.data.meshes.new(name)
        bm.to_mesh(me)
        bm.free()
        for mn in self.mats:
            me.materials.append(get_mat(mn))
        me.polygons.foreach_set('use_smooth', [True] * len(me.polygons))
        me.set_sharp_from_angle(angle=math.radians(35.0))
        me.update()
        ob = bpy.data.objects.new(name, me)
        ob['roadkit_ports'] = json.dumps(list(ports))
        col.objects.link(ob)
        return ob



# ---------------- collection management ----------------
def get_col(name):
    col = bpy.data.collections.get(name)
    if col is None:
        col = bpy.data.collections.new(name)
        bpy.context.scene.collection.children.link(col)
    return col


def wipe(name):
    """Remove a collection, its objects and their meshes (idempotent)."""
    col = bpy.data.collections.get(name)
    if col is None:
        return
    for ob in list(col.objects):
        me = ob.data
        bpy.data.objects.remove(ob, do_unlink=True)
        if me is not None and me.users == 0:
            bpy.data.meshes.remove(me)
    bpy.data.collections.remove(col)


# ---------------- straights (along +X, centred, 50 m) ----------------
def _straight(col, name, sec, length=STRAIGHT_L, rails=False):
    mb = MB()
    pl = Plan()
    h = length / 2
    lay(pl, WORLD, -h, h, sec)
    lay_ports(pl, WORLD, sec, -h, h)
    pl.build(mb)
    if rails:
        for sg in (1, -1):
            rail_along(mb, ident_xf(), [-h, h], sg * HWY_RAIL)
    return mb.finish(name, col, [port('a', (-h, 0), 180, sec['name']),
                                 port('b', (h, 0), 0, sec['name'])])


def build_straight_urban(col):
    return _straight(col, 'RW_Straight_Urban', sec_urban())


def build_straight_country(col):
    return _straight(col, 'RW_Straight_Country', sec_country())


def build_straight_motorway(col):
    return _straight(col, 'RW_Straight_Motorway', sec_motorway(), rails=True)


def _bridge_deck(mb, sec, xf, s0, s1):
    """Motorway on a deck: fascia and soffit come from the plan's skirt."""
    pl = Plan(xf=xf, skirt=DECK_DEPTH, skirt_mat='Concrete',
              soffit='Concrete')
    lay(pl, WORLD, s0, s1, sec)
    lay_ports(pl, WORLD, sec, s0, s1)
    pl.build(mb)


def build_straight_motorway_bridge(col):
    """Motorway on a concrete deck with parapets and one wall pier at
    mid-span, so that segments in a row give a pier every 50 m."""
    h = STRAIGHT_L / 2
    sec = sec_motorway(bridge=True)
    mb = MB()
    _bridge_deck(mb, sec, ident_xf(DECK_Z), -h, h)
    mb.box(-0.6, 0.6, -(HWY_HALF - 0.75), HWY_HALF - 0.75, 0.0, DECK_CLEAR,
           'ConcreteDark', top=False)
    return mb.finish('RW_Straight_Motorway_Bridge', col,
                     [port('a', (-h, 0, DECK_Z), 180, sec['name']),
                      port('b', (h, 0, DECK_Z), 0, sec['name'])])


# One straight per road style of kit.STYLES that the classic elements above
# do not show. These are the sections scripts/roadnet builds OSM roads from.
def _style_straight(name, style, deck=False, **kw):
    def build(col):
        sec = section_of(road_section(style, bridge=deck, **kw), name=name[3:])
        if not deck:
            return _straight(col, name, sec)
        h = STRAIGHT_L / 2
        mb = MB()
        _bridge_deck(mb, sec, ident_xf(DECK_Z), -h, h)
        mb.box(-0.5, 0.5, -(sec['half'] - 0.5), sec['half'] - 0.5, 0.0,
               DECK_CLEAR, 'ConcreteDark', top=False)
        return mb.finish(name, col, [port('a', (-h, 0, DECK_Z), 180, sec['name']),
                                     port('b', (h, 0, DECK_Z), 0, sec['name'])])
    build.__name__ = 'build_' + name[3:].lower()
    return build


def build_carriageway(name, lanes):
    """One direction of a motorway as its own road (how OSM maps it):
    0.5 strip, lanes, 2.5 hard shoulder, verges with guardrails."""
    def build(col):
        rs = road_section('motorway', lanes=lanes, oneway=True)
        sec = section_of(rs, name=name[3:])
        mb = MB()
        pl = Plan()
        h = STRAIGHT_L / 2
        lay(pl, WORLD, -h, h, sec)
        lay_ports(pl, WORLD, sec, -h, h)
        pl.build(mb)
        for sg in (1, -1):
            rail_along(mb, ident_xf(), [-h, h], sg * (sec['half'] + HWY_VERGE / 2))
        return mb.finish(name, col, [port('a', (-h, 0), 180, sec['name']),
                                     port('b', (h, 0), 0, sec['name'])])
    return build


# Tunnels: the road of a style inside a tube (no hard shoulder, a walkway
# on both sides, wall panels, vault with two light bands). The tube element
# shows its shell; the portal element is 20 m of open road, the portal wall
# and 20 m of tube.
def _tunnel(name, style, portal=False, **kw):
    def build(col):
        rs = road_section(style, tunnel=True, **kw)
        sec = section_of(rs, name=name[3:])
        h = 20.0 if portal else STRAIGHT_L / 2
        mb = MB()
        pl = Plan()
        lay(pl, WORLD, -h, h, sec)
        lay_ports(pl, WORLD, sec, -h, h)
        pl.build(mb)
        w = sec['full']
        ss = [0.0, h] if portal else [-h, h]
        tunnel_tube(mb, ident_xf(), ss, [w, w], [-w, -w], shell=[True],
                    caps=(not portal, True))
        if portal:
            tunnel_portal(mb, ident_xf(), 0.0, w, -w, -1)
        return mb.finish(name, col, [port('a', (-h, 0), 180, sec['name']),
                                     port('b', (h, 0), 0, sec['name'])],
                         dissolve=False)
    build.__name__ = 'build_' + name[3:].lower()
    return build


TUNNEL_BUILDERS = [
    _tunnel('RW_Tunnel_Motorway_2', 'motorway', oneway=True, lanes=2),
    _tunnel('RW_Tunnel_Motorway_3', 'motorway', oneway=True, lanes=3),
    _tunnel('RW_Tunnel_Main', 'main'),
    _tunnel('RW_Tunnel_Ramp', 'ramp', oneway=True),
    _tunnel('RW_Tunnel_Portal_Motorway_2', 'motorway', portal=True, oneway=True, lanes=2),
    _tunnel('RW_Tunnel_Portal_Motorway_3', 'motorway', portal=True, oneway=True, lanes=3),
    _tunnel('RW_Tunnel_Portal_Main', 'main', portal=True),
    _tunnel('RW_Tunnel_Portal_Ramp', 'ramp', portal=True, oneway=True),
]


STYLE_BUILDERS = [
    build_carriageway('RW_Straight_Carriageway_2', 2),
    build_carriageway('RW_Straight_Carriageway_3', 3),
    _style_straight('RW_Straight_Ramp', 'ramp', oneway=True),
    _style_straight('RW_Straight_Ramp_2', 'ramp', oneway=True, lanes=2),
    _style_straight('RW_Straight_Main', 'main'),
    _style_straight('RW_Straight_Main_4', 'main', lanes=4),
    _style_straight('RW_Straight_Minor', 'minor'),
    _style_straight('RW_Straight_Lane', 'lane'),
    _style_straight('RW_Straight_Service', 'service', lanes=1, oneway=True),
    _style_straight('RW_Straight_Residential', 'residential'),
    _style_straight('RW_Straight_Urban_Oneway', 'urban', oneway=True),
    _style_straight('RW_Straight_Urban_NoSidewalk', 'urban', sidewalk=(False, False)),
    _style_straight('RW_Straight_Country_Bridge', 'country', deck=True),
    _style_straight('RW_Straight_Urban_Bridge', 'urban', deck=True),
]


# ---------------- curves (90 deg left turn) ----------------
# Arc centre (0, R): entry port at the origin heading +X, exit port at
# (R, R) heading +Y. Straights butt onto the ports.
def _curve(col, name, sec, radius, rails=False):
    mb = MB()
    xf = arc_xf(radius)
    length = radius * math.pi / 2
    ss = stations(0.0, length, radius * math.radians(
        90.0 / arc_n(radius + sec['full'], 90.0)))
    pl = Plan(xf=xf)
    lay(pl, WORLD, 0.0, length, sec, cuts=ss)
    lay_ports(pl, WORLD, sec, 0.0, length)
    pl.build(mb)
    if rails:
        for sg in (1, -1):
            rail_along(mb, xf, ss, sg * HWY_RAIL)
    return mb.finish(name, col,
                     [xf_port('a', xf, 0.0, sec['name'], out=False),
                      xf_port('b', xf, length, sec['name'])], dissolve=False)


def build_curve_urban(col):
    return _curve(col, 'RW_Curve_Urban', sec_urban(), 20.0)


def build_curve_country(col):
    return _curve(col, 'RW_Curve_Country', sec_country(), 30.0)


def build_curve_motorway(col):
    return _curve(col, 'RW_Curve_Motorway', sec_motorway(), 75.0, rails=True)


# ---------------- junctions ----------------
CROSS_LEGS = [(1, 0), (-1, 0), (0, 1), (0, -1)]
T_LEGS = [(1, 0), (-1, 0), (0, 1)]


def _build_junction(col, name, sec, r, L, legs, urban):
    """Junction centred on the origin, legs along the axes, ports at L.

    Pavement: the legs' carriageways plus a rounded corner (radius r)
    between neighbouring legs; kerb, sidewalk and verge follow the corner.
    Urban = signalised: zebra and stop line on every leg. Country = the
    X road has priority, the Y legs give way."""
    mb = MB()
    pl = Plan()
    h, a = sec['half'], sec['half'] + r
    legset = set(legs)
    outer = [s for s in sec['spans'] if s[0] >= h - 1e-9 and s[1] > h]
    for d in legs:
        fr = Frame((0, 0), d)
        pl.strip(fr, 0.0, a, -h, h, 'Asphalt')
        lay(pl, fr, a, L, sec, skip=('centre',))
        lay_ports(pl, fr, sec, L)
    # a side without a leg: the through road's kerb / verge runs straight on
    for q in CROSS_LEGS:
        if q not in legset:
            lay(pl, Frame((0, 0), (q[1], -q[0])), -a, a, sec, side=1)
    # rounded corners between neighbouring legs
    for sx in (1, -1):
        for sy in (1, -1):
            if (sx, 0) not in legset or (0, sy) not in legset:
                continue
            c = (sx * a, sy * a)
            mid = math.degrees(math.atan2(-sy, -sx))
            a0, a1 = mid - 45.0, mid + 45.0
            n = arc_n(r, 90.0)
            pl.poly([(sx * h, sy * h)] + arc_pts(c, r, a0, a1, n), 'Asphalt')
            for u0, u1, mat, z in outer:
                pl.arc(c, r - (u1 - h), r - (u0 - h), a0, a1, mat, z, n)
            for lname, u, w, mat, _dash in sec['lines']:
                if lname.startswith('edge') and u > 0:
                    pl.arc(c, r + (h - u) - w / 2, r + (h - u) + w / 2,
                           a0, a1, mat, 0.0, n)
    # markings
    dash = (DASH_U, GAP_U) if urban else (DASH_C, GAP_C)
    for d in legs:
        fr = Frame((0, 0), d)
        if urban:
            zebra(pl, fr, a + 0.5, a + 0.5 + ZEBRA_LEN, h)
            s_stop = a + 0.5 + ZEBRA_LEN + 1.0
            # the inbound lane is on the left of the outward direction
            pl.strip(fr, s_stop, s_stop + 0.4, 0.0, h, 'MarkWhite')
            lay_line(pl, fr, s_stop + 0.4, L, 0.0, LW, 'MarkWhite', dash)
        elif d[0] != 0:                 # priority road
            lay_line(pl, fr, a, L, 0.0, LW, 'MarkWhite', dash)
        else:                           # side road gives way
            teeth(pl, fr, h + 0.25, h + 0.85, 0.15, h - 0.1)
            lay_line(pl, fr, h + 0.85, h + 0.85 + 10.0, 0.0)
            lay_line(pl, fr, h + 0.85 + 10.0, L, 0.0, LW, 'MarkWhite', dash)
    pl.build(mb)
    ports = [port('leg%d' % i, (L * d[0], L * d[1]),
                  math.degrees(math.atan2(d[1], d[0])), sec['name'])
             for i, d in enumerate(legs)]
    return mb.finish(name, col, ports)


def build_cross_urban(col):
    return _build_junction(col, 'RW_Cross_Urban', sec_urban(), URB_FILLET,
                           25.0, CROSS_LEGS, True)


def build_cross_country(col):
    return _build_junction(col, 'RW_Cross_Country', sec_country(), CUN_FILLET,
                           25.0, CROSS_LEGS, False)


def build_t_urban(col):
    return _build_junction(col, 'RW_T_Urban', sec_urban(), URB_FILLET,
                           25.0, T_LEGS, True)


def build_t_country(col):
    return _build_junction(col, 'RW_T_Country', sec_country(), CUN_FILLET,
                           25.0, T_LEGS, False)


# ---------------- roundabouts ----------------
def _build_roundabout(col, name, ir, rw, ll, r_entry, r_exit, isl_b, isl_l,
                      apron=1.5):
    """Roundabout with four country-road legs on the axes.

    ir = inner radius of the ring carriageway, rw = its width, ll = leg
    length beyond the ring. Each leg flares into the ring with an entry
    (r_entry) and an exit (r_exit) curve tangent to both, and carries a
    kerbed splitter island (half-width isl_b at the ring, length isl_l).
    Traffic circulates counter-clockwise: the entry lane is on the left of
    a leg's outward direction, and only it gets the give-way teeth."""
    mb = MB()
    pl = Plan()
    sec = sec_country()
    h, vw = sec['half'], CUN_VW
    R = ir + rw
    n_ring = 4 * int(math.ceil(arc_n(R + vw, 360.0) / 4.0))
    e_off = EDGE_IN                       # edge line centre from the edge
    s_in = math.sqrt(R * R - h * h) - 1.0  # leg edge, well inside the ring
    s_port = R + ll
    frames = [Frame((0, 0), (math.cos(math.radians(a)),
                             math.sin(math.radians(a))))
              for a in (0, 90, 180, 270)]
    # fillet circles in leg coordinates: side +1 = entry, -1 = exit
    fil = {}
    for sg, rf in ((1, r_entry), (-1, r_exit)):
        sc = math.sqrt((R + rf) ** 2 - (h + rf) ** 2)
        phi = math.degrees(math.atan2(h + rf, sc))   # where it meets the ring
        fil[sg] = (rf, sc, phi)
    s_f = max(f[1] for f in fil.values())

    # 1. verge under everything
    pl.disc((0, 0), R + vw, 'Grass', 0.0, n_ring)
    for fr in frames:
        pl.strip(fr, s_in, s_f, -h, h, 'Asphalt')      # throat
        lay(pl, fr, s_f, s_port, sec, skip=('centre',))
        lay_ports(pl, fr, sec, s_port)
        for sg, (rf, sc, phi) in fil.items():
            lay(pl, fr, sc, s_f, sec, side=sg)
            a_leg = -90.0 * sg                  # tangent point on the leg
            a_ring = -sg * (180.0 - phi)        # tangent point on the ring
            n = arc_n(rf, a_ring - a_leg)
            pl.arc((sc, sg * (h + rf)), rf - vw, rf, a_leg, a_ring, 'Grass',
                   0.0, n, fr)
    # 2. pavement: ring and flares
    pl.disc((0, 0), R, 'Asphalt', 0.0, n_ring)
    for fr in frames:
        for sg, (rf, sc, phi) in fil.items():
            c = (sc, sg * (h + rf))
            a_leg, a_ring = -90.0 * sg, -sg * (180.0 - phi)
            n = arc_n(rf, a_ring - a_leg)
            arc = arc_pts(c, rf, a_leg, a_ring, n)
            tx, ty = arc[-1]
            pl.poly(arc + [(tx * 0.93, ty * 0.93), (s_in, sg * h)], 'Asphalt',
                    0.0, fr)
            # edge line along the flare, tangent to leg and ring edge lines
            pl.arc(c, rf + e_off - LW / 2, rf + e_off + LW / 2, a_leg, a_ring,
                   'MarkWhite', 0.0, n, fr)
    # 3. ring lines: inner edge all round, outer edge between the legs
    pl.arc((0, 0), ir + e_off - LW / 2, ir + e_off + LW / 2, 0.0, 360.0,
           'MarkWhite', 0.0, n_ring)
    for k in range(4):
        a0 = 90.0 * k + fil[1][2]
        a1 = 90.0 * (k + 1) - fil[-1][2]
        if a1 > a0 + 0.5:
            pl.arc((0, 0), R - e_off - LW / 2, R - e_off + LW / 2, a0, a1,
                   'MarkWhite')
    if rw >= 10.0:                        # two-lane ring: dashed lane line
        rm = ir + rw / 2
        n = max(4, int(round(2 * math.pi * rm / 12.0)))
        for i in range(n):
            a0 = 360.0 * (i + 0.25) / n
            pl.arc((0, 0), rm - LW / 2, rm + LW / 2, a0, a0 + 180.0 / n,
                   'MarkWhite')
    # 4. legs: centre line, splitter island, give-way teeth on the entry
    r_base = R + 0.6
    s_tip = R + isl_l
    for fr in frames:
        lay_line(pl, fr, s_tip + 1.0, s_tip + 9.0, 0.0)
        lay_line(pl, fr, s_tip + 9.0, s_port, 0.0, LW, 'MarkWhite',
                 (DASH_C, GAP_C))
        beta = math.asin(isl_b / r_base)
        isl = [(r_base * math.cos(beta * t), r_base * math.sin(beta * t))
               for t in (-1.0, -0.5, 0.0, 0.5, 1.0)]
        isl += [(s_tip, 0.25), (s_tip + 0.35, 0.0), (s_tip, -0.25)]
        pl.poly(isl, 'Kerb', URB_SH, fr)
        rf, sc, phi = fil[1]
        cx, cy = sc, h + rf
        r0, r1 = R - e_off - LW / 2, R - e_off - LW / 2 + 0.6
        da = math.degrees(0.75 / R)                    # tooth pitch
        hw = math.degrees(0.25 / R)                    # half base
        ang = math.degrees(math.asin((isl_b + 0.45) / R))
        while ang < phi:
            ar = math.radians(ang)
            tip = (r1 * math.cos(ar), r1 * math.sin(ar))
            chk = ((r1 + 0.25) * math.cos(ar), (r1 + 0.25) * math.sin(ar))
            if math.hypot(chk[0] - cx, chk[1] - cy) < rf + e_off:
                break                      # the flare has become too narrow
            b0, b1 = math.radians(ang - hw), math.radians(ang + hw)
            pl.poly([(r0 * math.cos(b0), r0 * math.sin(b0)), tip,
                     (r0 * math.cos(b1), r0 * math.sin(b1))], 'MarkWhite',
                    0.0, fr)
            ang += da
    # 5. central island: overrunnable apron, kerb, grass
    if apron > 0:
        pl.disc((0, 0), ir, 'Sidewalk', 0.03, n_ring)
    pl.disc((0, 0), ir - apron, 'Kerb', 0.15, n_ring)
    pl.disc((0, 0), ir - apron - 0.3, 'Grass', 0.15, n_ring)
    pl.build(mb)
    ports = [port('leg%d' % i, fr.pt(s_port, 0.0), 90.0 * i, sec['name'])
             for i, fr in enumerate(frames)]
    return mb.finish(name, col, ports)


def build_roundabout_s(col):
    return _build_roundabout(col, 'RW_Roundabout_S', 7.0, 7.5, 20.0,
                             12.0, 15.0, 1.0, 5.0)


def build_roundabout_m(col):
    return _build_roundabout(col, 'RW_Roundabout_M', 13.0, 9.0, 25.0,
                             15.0, 20.0, 1.25, 7.0)


def build_roundabout_l(col):
    return _build_roundabout(col, 'RW_Roundabout_L', 21.0, 11.0, 30.0,
                             20.0, 25.0, 1.5, 9.0, apron=0.0)


# ---------------- multi-level motorway ----------------
def build_overpass(col):
    """Motorway (upper, along +Y) crossing a country road (lower, along +X)
    on two wall piers that stand clear of the lower road's verges."""
    mb = MB()
    h = STRAIGHT_L / 2
    low, up = sec_country(), sec_motorway(bridge=True)
    pl = Plan()
    lay(pl, WORLD, -h, h, low)
    lay_ports(pl, WORLD, low, -h, h)
    pl.build(mb)
    # upper deck: drawn along +X, turned to +Y and lifted
    _bridge_deck(mb, up, lambda s, u, z: (-u, s, z + DECK_Z), -h, h)
    for sg in (1, -1):
        mb.box(-(HWY_HALF - 0.75), HWY_HALF - 0.75, sg * 8.0 - 0.5,
               sg * 8.0 + 0.5, 0.0, DECK_CLEAR, 'ConcreteDark', top=False)
    return mb.finish('RW_Overpass_Motorway', col,
                     [port('low_a', (-h, 0), 180, low['name']),
                      port('low_b', (h, 0), 0, low['name']),
                      port('up_a', (0, -h, DECK_Z), 270, up['name']),
                      port('up_b', (0, h, DECK_Z), 90, up['name'])])


def _ramp(col, name, xf, length, step):
    """One-lane ramp on its own deck, rising from the ground to deck level
    with level ends; columns where it is clear of the ground."""
    mb = MB()
    sec = sec_ramp()
    ss = stations(0.0, length, step)
    pl = Plan(xf=xf, skirt=RAMP_DEPTH, skirt_mat='Concrete',
              soffit='Concrete')
    lay(pl, WORLD, 0.0, length, sec, cuts=ss)
    lay_ports(pl, WORLD, sec, 0.0, length)
    pl.build(mb)
    for sg in (1, -1):
        rail_along(mb, xf, ss, sg * RAMP_RAIL)
    n = max(1, int(round(length / 20.0)))
    for k in range(n):
        x, y, z = xf(length * (k + 0.5) / n, 0.0, 0.0)
        if z - RAMP_DEPTH > 1.0:
            mb.cyl(x, y, 0.0, z - RAMP_DEPTH + 0.08, 0.6, 'ConcreteDark',
                   segs=12, top=False)
    return mb.finish(name, col,
                     [xf_port('a', xf, 0.0, sec['name'], out=False),
                      xf_port('b', xf, length, sec['name'])], dissolve=False)


def build_ramp_loop(col):
    """270 deg loop ramp (radius 25 m) rising from the ground to deck level."""
    radius = 25.0
    length = radius * math.radians(270.0)
    return _ramp(col, 'RW_Ramp_Loop', arc_xf(radius, DECK_Z, length), length,
                 radius * math.radians(5.0))


def build_ramp_flyover(col):
    """Directional ramp: a sweeping 90 deg left curve rising to deck level."""
    ctrl = ((0, 0), (50, 0), (100, 30), (100, 80))
    pts = []
    for i in range(401):
        t = i / 400.0
        it = 1.0 - t
        w = (it ** 3, 3 * it * it * t, 3 * it * t * t, t ** 3)
        pts.append((sum(k * c[0] for k, c in zip(w, ctrl)),
                    sum(k * c[1] for k, c in zip(w, ctrl))))
    xf, length = polyline_xf(pts, DECK_Z)
    return _ramp(col, 'RW_Ramp_Flyover', xf, length, 3.0)


# ---------------- entry / exit lanes ----------------
def _build_slip(col, name, lane_len, is_exit):
    """Full 2x2 motorway with an acceleration (entry) or deceleration (exit)
    lane on the right of the carriageway that travels +X (the -Y one).

    Entry, in travel direction: the ramp arrives alongside (ramp port at
    x = 0), a painted nose (GORE) leads its lane next to the slow lane, the
    lane runs parallel for lane_len behind a wide dashed line, then tapers
    out (TAPER). The exit is the same drawing run backwards: taper, lane,
    nose, ramp port at the far end. Chevrons point at oncoming traffic."""
    mb = MB()
    pl = Plan()
    sec = sec_motorway()
    total = GORE + lane_len + TAPER + SLIP_TAIL
    y_ramp = -(HWY_HALF + RAMP_W / 2)            # ramp axis at its port
    y_edge = -HWY_EDGE_OUT                       # slow lane's right line
    y_lane = y_edge - HWY_LANE                   # added lane's right line
    ramp_l = y_ramp + (RAMP_W / 2 - EDGE_IN)     # ramp lane lines at the port
    ramp_r = y_ramp - (RAMP_W / 2 - EDGE_IN)

    def tt(x):
        return total - x if is_exit else x

    def shape(x):
        """(gore line or None, right edge line, footprint edge, verge
        width, rail offset from the footprint edge) at x."""
        t = tt(x)
        if t <= GORE:
            f = smooth(t / GORE)
            return (ramp_l + (y_edge - ramp_l) * f,
                    ramp_r + (y_lane - ramp_r) * f,
                    ramp_r + (y_lane - ramp_r) * f - (EDGE_IN + (3.0 - EDGE_IN) * f),
                    HWY_VERGE * f, 0.10 + 0.15 * f)
        if t <= GORE + lane_len:
            return None, y_lane, y_lane - 3.0, HWY_VERGE, 0.25
        f = smooth((t - GORE - lane_len) / TAPER)
        ln = y_lane + HWY_LANE * f
        return None, ln, ln - 3.0, HWY_VERGE, 0.25

    def x_of(t):
        return total - t if is_exit else t

    lay(pl, WORLD, 0.0, total, sec, skip=('edge_outR',))
    pl.port((0.0, ramp_r - 1.0), (0.0, HWY_HALF + 0.05))
    pl.port((total, ramp_r - 1.0), (total, HWY_HALF + 0.05))
    # stations in t, mapped to x in ascending order
    ts = (stations(0.0, GORE, 5.0) + [GORE + lane_len]
          + stations(GORE + lane_len, GORE + lane_len + TAPER, 5.0)[1:]
          + [total])
    xs = sorted(x_of(t) for t in ts)
    for xa, xb in zip(xs, xs[1:]):
        ma, la, ea, va, _ra = shape(xa)
        mb_, lb, eb, vb, _rb = shape(xb)
        pl.poly([(xa, -HWY_HALF + 1.0), (xb, -HWY_HALF + 1.0),
                 (xb, eb + vb), (xa, ea + va)], 'Asphalt')
        pl.poly([(xa, ea + va), (xb, eb + vb), (xb, eb), (xa, ea)], 'Grass')
        pl.poly([(xa, la + LW / 2), (xb, lb + LW / 2), (xb, lb - LW / 2),
                 (xa, la - LW / 2)], 'MarkWhite')
        if ma is not None and mb_ is not None:
            pl.poly([(xa, ma + LW / 2), (xb, mb_ + LW / 2),
                     (xb, mb_ - LW / 2), (xa, ma - LW / 2)], 'MarkWhite')
    # slow lane's right line: solid along the nose, wide dashes along the lane
    g0, g1 = sorted((x_of(0.0), x_of(GORE)))
    lay_line(pl, WORLD, g0, g1, y_edge)
    l0, l1 = sorted((x_of(GORE), x_of(GORE + lane_len)))
    lay_line(pl, WORLD, l0, l1, y_edge, LW_WIDE, 'MarkWhite', (DASH_H, GAP_H))
    # chevrons in the nose, tips pointing upstream (-X)
    th = 0.6
    xc = g0 + 3.0
    while xc < g1 - 3.0:
        yh = y_edge - 0.25
        w = yh - (shape(xc)[0] + 0.25)
        xe = xc + w                      # arm ends, downstream of the tip
        if w >= 0.8 and xe + th < g1 and shape(xe + th)[0] + 0.25 < yh - 0.5:
            ym = yh - w / 2
            pl.poly([(xe, yh), (xc, ym), (xe, shape(xe)[0] + 0.25),
                     (xe + th, shape(xe + th)[0] + 0.25), (xc + th, ym),
                     (xe + th, yh)], 'MarkWhite')
        xc += 4.0
    pl.build(mb)
    guardrail(mb, [(0.0, HWY_RAIL, 0.0), (total, HWY_RAIL, 0.0)])
    guardrail(mb, [(x, shape(x)[2] + shape(x)[4], 0.0) for x in xs])
    x_ramp = total if is_exit else 0.0
    return mb.finish(name, col,
                     [port('a', (0, 0), 180, sec['name']),
                      port('b', (total, 0), 0, sec['name']),
                      port('ramp', (x_ramp, y_ramp), 0 if is_exit else 180,
                           'ramp')])


def build_ramp_entry(col):
    """Entry: ramp port, painted nose, 200 m acceleration lane, taper."""
    return _build_slip(col, 'RW_Ramp_Entry', ACC, False)


def build_ramp_exit(col):
    """Exit: taper, 150 m deceleration lane, painted nose, ramp port."""
    return _build_slip(col, 'RW_Ramp_Exit', DEC, True)


# ---------------- props ----------------
def build_streetlight(col):
    mb = MB()
    mb.cyl(0, 0, 0.0, 0.3, 0.35, 'ConcreteDark')                 # base
    mb.cyl(0, 0, 0.3, 9.05, 0.14, 'MetalDark')                   # pole
    mb.box(-0.06, 0.06, 0.10, 2.80, 8.80, 8.95, 'MetalDark',
           bottom=True)                                          # arm
    mb.box(-0.225, 0.225, 2.25, 3.15, 8.70, 8.90, 'SignalBody',
           bottom=True)                                          # head
    mb.box(-0.175, 0.175, 2.35, 3.05, 8.66, 8.70, 'LampGlow',
           top=False, bottom=True)                               # lens
    return mb.finish('RW_Streetlight', col)


def build_traffic_light(col):
    mb = MB()
    mb.cyl(0, 0, 0.0, 0.3, 0.30, 'ConcreteDark')
    mb.cyl(0, 0, 0.3, 6.0, 0.12, 'MetalDark')
    mb.box(-0.05, 0.05, 0.10, 4.0, 5.80, 5.92, 'MetalDark',
           bottom=True)                                          # mast arm
    mb.box(-0.175, 0.175, 3.75, 4.05, 4.72, 5.86, 'SignalBody',
           bottom=True)                                          # head
    for zc, mat in ((5.55, 'LightRed'), (5.20, 'LightAmber'),
                    (4.85, 'LightGreen')):
        mb.box(-0.10, 0.10, 3.71, 3.76, zc - 0.12, zc + 0.12, mat,
               bottom=True)
    return mb.finish('RW_TrafficLight', col)


def build_guardrail_straight(col):
    mb = MB()
    guardrail(mb, [(-STRAIGHT_L / 2, 0, 0), (STRAIGHT_L / 2, 0, 0)])
    return mb.finish('RW_Guardrail_Straight', col)


def build_barrier_twc(col):
    """Concrete barrier, 50 m; the underside is left open."""
    mb = MB()
    prof = [(-0.40, 0.0), (0.40, 0.0), (0.12, 0.80), (-0.12, 0.80)]
    mb.sweep([(-STRAIGHT_L / 2, 0, 0), (STRAIGHT_L / 2, 0, 0)],
             prof, 'Concrete', skip=(0,))
    return mb.finish('RW_Barrier_TWC', col)


def build_bridge_pier(col):
    mb = MB()
    mb.box(-0.6, 0.6, -4.0, 4.0, 0.0, 5.0, 'ConcreteDark', top=False)  # wall
    mb.box(-1.1, 1.1, -4.5, 4.5, 5.0, 5.6, 'Concrete', bottom=True)    # cap
    return mb.finish('RW_Bridge_Pier', col)


def build_zebra(col):
    """20 m urban road with a mid-block zebra crossing."""
    mb = MB()
    pl = Plan()
    sec = sec_urban(centre=False)
    lay(pl, WORLD, -10.0, 10.0, sec)
    lay_ports(pl, WORLD, sec, -10.0, 10.0)
    zebra(pl, WORLD, -ZEBRA_LEN / 2, ZEBRA_LEN / 2, sec['half'])
    for a, b in ((-10.0, -4.0), (4.0, 10.0)):
        lay_line(pl, WORLD, a, b, 0.0, LW, 'MarkWhite', (DASH_U, GAP_U))
    pl.build(mb)
    return mb.finish('RW_Zebra', col, [port('a', (-10, 0), 180, 'urban'),
                                       port('b', (10, 0), 0, 'urban')])


# ---------------- checks ----------------
def zfight_report(ob, near=0.02):
    """Count triangles that have another, parallel face of the same object
    directly over / under their centroid: 'same' = facing the same way
    within `near` metres (they fight for the depth buffer), 'back' = back to
    back within 1 mm (a hidden duplicate surface). Both must be 0."""
    bm = bmesh.new()
    bm.from_mesh(ob.data)
    bmesh.ops.triangulate(bm, faces=bm.faces[:])
    bm.faces.ensure_lookup_table()
    bvh = BVHTree.FromBMesh(bm)
    same = back = 0
    for f in bm.faces:
        if f.calc_area() < 1e-6:
            continue
        c, n = f.calc_center_median(), f.normal
        hit_same = hit_back = False
        for pos, nrm, idx, dist in bvh.find_nearest_range(c, near):
            if idx == f.index or nrm is None:
                continue
            d = pos - c
            if (d - d.dot(n) * n).length > 1e-4:
                continue
            dot = nrm.dot(n)
            if dot > 0.95:
                hit_same = True
            elif dot < -0.95 and dist < 1e-3:
                hit_back = True
        same += hit_same
        back += hit_back
    tris = len(bm.faces)
    bm.free()
    return {'tris': tris, 'same': same, 'back': back}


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
] + STYLE_BUILDERS + TUNNEL_BUILDERS


def export_glbs(obs):
    """One GLB per element, exported at the origin (local frame)."""
    made = []
    for ob in obs:
        bpy.ops.object.select_all(action='DESELECT')
        ob.select_set(True)
        bpy.context.view_layer.objects.active = ob
        path = os.path.join(GLB_DIR, ob.name + '.glb')
        bpy.ops.export_scene.gltf(filepath=path, use_selection=True,
                                  export_format='GLB', export_apply=True,
                                  export_extras=True)
        made.append(os.path.basename(path))
    return made


def write_manifest(obs):
    """roadkit.json: what a road builder needs to place and join elements."""
    elements = {}
    for ob in obs:
        xs = [v.co.x for v in ob.data.vertices]
        ys = [v.co.y for v in ob.data.vertices]
        zs = [v.co.z for v in ob.data.vertices]
        elements[ob.name] = {
            'glb': 'glb/' + ob.name + '.glb',
            'bounds': [[round(min(xs), 3), round(min(ys), 3), round(min(zs), 3)],
                       [round(max(xs), 3), round(max(ys), 3), round(max(zs), 3)]],
            'ports': json.loads(ob['roadkit_ports']),
        }
    doc = {
        'frame': 'Blender: metres, Z up, heading in degrees CCW from +X; '
                 'the GLBs are Y up (glTF), so x, y, z here is x, z, -y there',
        'traffic': 'right',
        'sections': {s['name']: {'half_pavement': s['half'],
                                 'half_width': round(s['full'], 3)}
                     for s in (sec_urban(), sec_country(), sec_motorway(),
                               sec_motorway(bridge=True), sec_ramp())},
        'styles': {k: {kk: vv for kk, vv in road_section(k).items()
                       if kk in ('lanes', 'lane_w', 'band', 'ml', 'mr',
                                 'edge', 'out_l', 'out_r')}
                   for k in STYLES},
        'elements': elements,
    }
    with open(MANIFEST_PATH, 'w') as fh:
        json.dump(doc, fh, indent=1)
        fh.write('\n')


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
    checks = {ob.name: zfight_report(ob) for ob in obs}
    glbs = export_glbs(obs)
    write_manifest(obs)
    layout_grid(obs)
    if not globals().get('ROADKIT_NO_SAVE'):
        bpy.ops.wm.save_as_mainfile(filepath=BLEND_PATH)
    return {
        'elements': len(obs),
        'names': [ob.name for ob in obs],
        'glb_count': len(glbs),
        'blend': BLEND_PATH,
        'glb_dir': GLB_DIR,
        'manifest': MANIFEST_PATH,
        'zfight': {k: v for k, v in checks.items() if v['same'] or v['back']},
        'tris': sum(v['tris'] for v in checks.values()),
    }


result = main()
