#!/usr/bin/env python3
"""Parametric European rail kit for ProvPilot (Godot 4 / flight sim).

The railway counterpart of scripts/road_kit/generate_roadkit.py: builds a
modular standard gauge kit inside Blender. Every element is ONE mesh object
with several material slots, named ``RR_<Type>``, drawn in metres to Swiss
practice: gauge 1.435 m, UIC 60 rails, concrete sleepers every 0.6 m, track
centres 3.8 m, 15 kV catenary with the contact wire 5.3 m over the rails,
platforms 0.55 m over the rails with the edge 1.65 m from the track axis.

Elements
  track       straights and curves, single and double, with catenary
  turnouts    simple turnouts EW 300-1:9 and EW 185-1:9 left / right,
              crossovers and a scissors crossover between two tracks,
              diamond crossing, double slip
  ends        buffer stop, level crossing with barriers
  tunnels     single and double track tube, portals
  bridges     girder deck, masonry arch viaduct, steel through truss
  stations    side platforms, island platform (with roofs), station
              building, shelter
  props       catenary mast, gantries, main and dwarf signal, point
              machine, relay cabinet, barrier

How it is made: see rail_kit/railkit.py. A track is drawn as a plan like a
road (bed, sleepers, rails as regions of one overlay), so turnouts and
crossings are simply paths that run into each other.

Conventions
  - 1 BU = 1 m. Z = 0 is the SLEEPER TOP; the rail top is at 0.172.
  - Straights run along +X centred on the origin; curves and turnouts start
    at the origin heading +X.
  - Ports are listed in railkit.json and in each object's ``railkit_ports``
    custom property: position, heading (deg CCW from +X, out of the
    element), section ('single', 'double' = two tracks 3.8 m apart about
    the port, 'main' = the road of a level crossing).
  - Outputs in OUT_DIR: RailKit_EU.blend, railkit.json and glb/*.glb.

Run headless:  blender --background --python generate_railkit.py
Run in the GUI (blender-mcp): set KIT_DIR and OUT_DIR_OVERRIDE, exec this file.
"""
import bpy, bmesh, importlib, json, math, os, sys
from mathutils.bvhtree import BVHTree

KIT_DIR = (globals().get('KIT_DIR')
           or (os.path.dirname(os.path.abspath(__file__))
               if '__file__' in globals()
               else os.path.join(os.getcwd(), 'scripts', 'rail_kit')))
for _p in (KIT_DIR, os.path.normpath(os.path.join(KIT_DIR, '..', 'road_kit'))):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import kit
import railkit as rk
importlib.reload(kit)
importlib.reload(rk)
from kit import Plan, port
from railkit import Path, Trace

OUT_DIR = (globals().get('OUT_DIR_OVERRIDE')
           or os.environ.get('RAILKIT_OUT')
           or os.path.normpath(os.path.join(KIT_DIR, '..', '..', 'scenery', 'rails', 'railkit_eu')))
GLB_DIR = os.path.join(OUT_DIR, 'glb')
BLEND_PATH = os.path.join(OUT_DIR, 'RailKit_EU.blend')
MANIFEST_PATH = os.path.join(OUT_DIR, 'railkit.json')
SP = rk.TRACK_SPACING / 2.0
WIDE = rk.BED_HALF + 12.0


def get_mat(name):
    m = bpy.data.materials.get(name)
    if m is None:
        m = bpy.data.materials.new(name)
    m.use_nodes = True
    bsdf = m.node_tree.nodes.get('Principled BSDF')
    if bsdf:
        col, rough, metal = rk.MAT_DEFS[name]
        bsdf.inputs['Base Color'].default_value = col
        bsdf.inputs['Roughness'].default_value = rough
        bsdf.inputs['Metallic'].default_value = metal
        if name in rk.EMISSIVE:
            bsdf.inputs['Emission Color'].default_value = col
            bsdf.inputs['Emission Strength'].default_value = 4.0
    return m


class MB(kit.Sink):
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
        try:
            f = self.bm.faces.new([self.bm.verts.new(p) for p in pts])
        except ValueError:
            return None
        f.material_index = self.mi(rk.side_mat(pts, mat))
        if uvs is None:
            uvs = [(p[0], p[1]) for p in pts]
        for loop, uv in zip(f.loops, uvs):
            loop[self.uv].uv = uv
        return f

    def finish(self, name, col, ports=(), dissolve=True):
        bm = self.bm
        bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=1e-4)
        bmesh.ops.dissolve_degenerate(bm, dist=1e-5, edges=bm.edges[:])
        if dissolve:
            bmesh.ops.dissolve_limit(bm, angle_limit=math.radians(0.1), verts=bm.verts[:], edges=bm.edges[:],
                                     delimit={'MATERIAL'})
        else:
            try:
                bmesh.ops.join_triangles(bm, faces=bm.faces[:], cmp_materials=True,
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
        ob['railkit_ports'] = json.dumps(list(ports))
        col.objects.link(ob)
        return ob


def get_col(name):
    col = bpy.data.collections.get(name)
    if col is None:
        col = bpy.data.collections.new(name)
        bpy.context.scene.collection.children.link(col)
    return col


def wipe(name):
    col = bpy.data.collections.get(name)
    if col is None:
        return
    for ob in list(col.objects):
        me = ob.data
        bpy.data.objects.remove(ob, do_unlink=True)
        if me is not None and me.users == 0:
            bpy.data.meshes.remove(me)
    bpy.data.collections.remove(col)


def sec_name(offsets):
    return 'single' if len(offsets) == 1 else 'double'


def side_of(o):
    return 1 if o >= 0 else -1


def lift(z0):
    return lambda x, y, z: (x, y, z + z0)


# ---------------- plain track ----------------
def el_straight(name, offsets, cat=True, length=rk.STRAIGHT_L):
    def build(col):
        h = length / 2
        mb = MB()
        pl = Plan(skirt=0.0)
        paths = [Path.straight((-h, o), (h, o)) for o in offsets]
        rk.lay_tracks(pl, [(p, 0.0, length) for p in paths])
        pl.port((-h, -WIDE), (-h, WIDE))
        pl.port((h, -WIDE), (h, WIDE))
        pl.build(mb)
        rk.shoulders(mb, pl)
        if cat:
            for p, o in zip(paths, offsets):
                rk.catenary(mb, p, 0.0, length, side=side_of(o))
        return mb.finish(name, col, [port('a', (-h, 0), 180, sec_name(offsets)), port('b', (h, 0), 0, sec_name(offsets))])
    return build


def el_curve(name, offsets, radius, sweep, cat=True):
    def build(col):
        mb = MB()
        centre = Trace().arc(radius, sweep).path()
        paths = [rk.offset_path(centre, o) for o in offsets]
        pl = Plan(skirt=0.0)
        rk.lay_tracks(pl, [(p, 0.0, p.length) for p in paths])
        rk.lay_port(pl, centre, 0.0)
        rk.lay_port(pl, centre, centre.length)
        pl.build(mb)
        rk.shoulders(mb, pl)
        if cat:
            for p, o in zip(paths, offsets):
                rk.catenary(mb, p, 0.0, p.length, side=side_of(o), span=40.0)
        return mb.finish(name, col, [rk.path_port('a', centre, 0.0, sec_name(offsets), out=False),
                                     rk.path_port('b', centre, centre.length, sec_name(offsets))], dissolve=False)
    return build


# ---------------- turnouts and crossings ----------------
def el_switch(name, ew, hand):
    """Simple turnout: port a at the toe, b straight on, c the diverging track."""
    def build(col):
        mb = MB()
        radius, n = ew
        main, div, ang, L = rk.turnout_paths(radius, n, hand)
        pl = Plan(skirt=0.0)
        rk.lay_bed(pl, main, 0.0, L)
        rk.lay_bed(pl, div, 0.0, div.length)
        rk.lay_turnout_sleepers(pl, main, [div], 0.0, L)
        fs = rk.frog_s(radius)
        rk.lay_check_rails(pl, main, fs, -hand)
        rk.lay_check_rails(pl, div, fs, hand)
        rk.lay_rails(pl, main, 0.0, L)
        rk.lay_rails(pl, div, 0.0, div.length)
        rk.lay_port(pl, main, 0.0)
        rk.lay_port(pl, main, L)
        rk.lay_port(pl, div, div.length)
        pl.build(mb)
        rk.shoulders(mb, pl)
        rk.switch_motor(mb, (1.2, -hand * 2.05, 0.0), (1.0, 0.0) if hand > 0 else (-1.0, 0.0))
        rk.catenary(mb, main, 0.0, L, side=-hand, span=L)
        rk.catenary(mb, div, 0.0, div.length, masts=False, span=div.length)
        return mb.finish(name, col, [rk.path_port('a', main, 0.0, 'single', out=False), rk.path_port('b', main, L, 'single'),
                                     rk.path_port('c', div, div.length, 'single')])
    return build


def crossover_path(y0, hand, x0, ew=rk.EW_300, spacing=rk.TRACK_SPACING):
    radius, n = ew
    a = math.atan(1.0 / n)
    m = (spacing - 2.0 * radius * (1.0 - math.cos(a))) / math.sin(a)
    return Trace((x0, y0)).arc(radius, hand * math.degrees(a)).line(m).arc(radius, -hand * math.degrees(a)).path()


def el_crossover(name, hands, length=80.0):
    """Two tracks 3.8 m apart with a crossover (hands = (+1,): from the right
    track to the left one in +X; (-1,): the other way; both: scissors)."""
    def build(col):
        mb = MB()
        h = length / 2
        A = Path.straight((-h, -SP), (h, -SP))
        B = Path.straight((-h, SP), (h, SP))
        probe = crossover_path(0.0, 1, 0.0)
        x0 = -probe.p[-1][0] / 2.0
        xs = [crossover_path(-hd * SP, hd, x0) for hd in hands]
        pl = Plan(skirt=0.0)
        for p in (A, B):
            rk.lay_bed(pl, p, 0.0, length)
        for x in xs:
            rk.lay_bed(pl, x, 0.0, x.length)
        for p in (A, B):
            rk.lay_turnout_sleepers(pl, p, xs, 0.0, length, reach=SP + 0.05)
        for p in [A, B] + xs:
            rk.lay_rails(pl, p, 0.0, p.length)
        pl.port((-h, -WIDE), (-h, WIDE))
        pl.port((h, -WIDE), (h, WIDE))
        pl.build(mb)
        rk.shoulders(mb, pl)
        for p, sd in ((A, -1), (B, 1)):
            rk.catenary(mb, p, 0.0, length, side=sd, span=40.0)
        for x in xs:
            rk.catenary(mb, x, 0.0, x.length, masts=False, span=x.length)
        return mb.finish(name, col, [port('a', (-h, 0), 180, 'double'), port('b', (h, 0), 0, 'double')])
    return build


def el_diamond(name, slips, n=9.0, length=44.0, radius=190.0):
    """Two tracks crossing at 1 : n; slips = 0 (diamond), 2 (double slip)."""
    def build(col):
        mb = MB()
        h = length / 2
        a = math.atan(1.0 / n)
        ad = math.degrees(a)
        T1 = Path.straight((-h, 0.0), (h, 0.0))
        T2 = Path.straight((-h * math.cos(a), -h * math.sin(a)), (h * math.cos(a), h * math.sin(a)))
        t = radius * math.tan(a / 2.0)
        sl = []
        if slips:
            sl.append(Trace((-h, 0.0)).line(h - t).arc(radius, ad).line(h - t).path())
            sl.append(Trace(T2.p[0], ad).line(h - t).arc(radius, -ad).line(h - t).path())
        pl = Plan(skirt=0.0)
        for p in (T1, T2):
            rk.lay_bed(pl, p, 0.0, length)
        rk.lay_turnout_sleepers(pl, T1, [T2], 0.0, length)
        far = 2.0 / math.sin(a)                      # beyond: T2 has its own sleepers
        if h > far:
            rk.lay_sleepers(pl, T2, 0.0, h - far)
            rk.lay_sleepers(pl, T2, h + far, length)
        for p in [T1, T2] + sl:
            rk.lay_rails(pl, p, 0.0, p.length)
        for p in (T1, T2):
            rk.lay_port(pl, p, 0.0)
            rk.lay_port(pl, p, length)
        pl.build(mb)
        rk.shoulders(mb, pl)
        for p in (T1, T2):
            rk.catenary(mb, p, 0.0, length, masts=False, span=length)
        return mb.finish(name, col, [rk.path_port('a', T1, 0.0, 'single', out=False), rk.path_port('b', T1, length, 'single'),
                                     rk.path_port('c', T2, 0.0, 'single', out=False), rk.path_port('d', T2, length, 'single')])
    return build


def build_buffer_stop(col):
    """20 m of track that ends at a buffer stop."""
    mb = MB()
    p = Path.straight((-10.0, 0.0), (10.0, 0.0))
    pl = Plan(skirt=0.0)
    rk.lay_tracks(pl, [(p, 0.0, 19.0)])
    rk.lay_port(pl, p, 0.0)
    pl.build(mb)
    rk.shoulders(mb, pl)
    rk.buffer_stop(mb, (7.0, 0.0, 0.0), (1.0, 0.0))
    return mb.finish('RR_Buffer_Stop', col, [port('a', (-10, 0), 180, 'single')])


def build_level_crossing(col):
    """20 m of track crossed by a 7 m road (along Y) with barriers."""
    mb = MB()
    p = Path.straight((-10.0, 0.0), (10.0, 0.0))
    pl = Plan(skirt=0.0)
    rk.lay_bed(pl, p, 0.0, 20.0)
    rk.lay_sleepers(pl, p, 0.0, 20.0)
    road = Path.straight((0.0, -9.0), (0.0, 9.0))
    rk.strip(pl, road, 0.0, 18.0, -3.5, 3.5, 'Asphalt', rk.RAIL_H)
    for u in (-3.25, 3.25):
        rk.strip(pl, road, 0.0, 18.0, u - 0.075, u + 0.075, 'MarkWhite', rk.RAIL_H)
    for a, b in ((0.0, 5.2), (12.8, 18.0)):
        rk.strip(pl, road, a, b, -0.075, 0.075, 'MarkWhite', rk.RAIL_H)
    for s in (5.2, 12.4):
        rk.strip(pl, road, s, s + 0.4, -3.5 if s > 9 else 0.0, 0.0 if s > 9 else 3.5, 'MarkWhite', rk.RAIL_H)
    rk.lay_rails(pl, p, 0.0, 20.0)
    rk.lay_port(pl, p, 0.0)
    rk.lay_port(pl, p, 20.0)
    pl.port((-WIDE, -9.0), (WIDE, -9.0))
    pl.port((-WIDE, 9.0), (WIDE, 9.0))
    pl.build(mb)
    rk.shoulders(mb, pl, wall_mat='Asphalt')
    rk.barrier(mb, (4.1, -4.4, 0.0), (-1.0, 0.0))
    rk.barrier(mb, (-4.1, 4.4, 0.0), (1.0, 0.0))
    rk.catenary(mb, p, 0.0, 20.0, masts=False, span=20.0)
    return mb.finish('RR_Level_Crossing', col, [port('a', (-10, 0), 180, 'single'), port('b', (10, 0), 0, 'single'),
                                                port('road_a', (0, -9), 270, 'main'), port('road_b', (0, 9), 90, 'main')])


# ---------------- tunnels ----------------
def el_tunnel(name, offsets, portal=False):
    """Tube: slab floor, walls, a vault per track. With portal: 20 m of open
    track, the portal wall and 20 m of tube."""
    def build(col):
        mb = MB()
        h = 20.0 if portal else rk.STRAIGHT_L / 2
        L = 2 * h
        t0 = h if portal else 0.0                     # tube from here (path stations)
        paths = [Path.straight((-h, o), (h, o)) for o in offsets]
        pl = Plan(skirt=0.0)
        for p in paths:
            if portal:
                rk.lay_bed(pl, p, 0.0, t0)
            rk.strip(pl, p, t0, L, -rk.TUN_HALF, rk.TUN_HALF, 'TunnelFloor')
        rk.lay_tracks(pl, [(p, 0.0, L) for p in paths], bed=None)
        pl.port((-h, -WIDE), (-h, WIDE))
        pl.port((h, -WIDE), (h, WIDE))
        pl.build(mb)
        x_mouth = -h + t0
        rk.shoulders(mb, pl, keep=lambda P, Q: max(P[0], Q[0]) <= x_mouth + 1e-6)

        # the lining starts behind the portal wall
        back = rk.TUN_PORTAL_T if portal else 0.0
        ports = [((h, -WIDE), (h, WIDE)), ((x_mouth + back, -WIDE), (x_mouth + back, WIDE))]
        rk.tunnel_lining(mb, [(p, t0 + back, L) for p in paths], rk.wall_dist_parallel(offsets), lambda x, y: 0.0, ports,
                         shell=True)
        if portal:
            rk.portal_wall(mb, (x_mouth, 0.0), (0.0, 1.0), (-1.0, 0.0), list(offsets), 0.0)
        for p in paths:
            if portal:
                rk.catenary(mb, p, 0.0, t0, masts=False, span=t0)
            rk.catenary(mb, p, t0, L, masts=False, span=L - t0, sys_h=rk.SYS_H_TUNNEL)
        return mb.finish(name, col, [port('a', (-h, 0), 180, sec_name(offsets)), port('b', (h, 0), 0, sec_name(offsets))],
                         dissolve=False)
    return build


# ---------------- bridges ----------------
def _deck_cat(mb, paths, offsets, length):
    for p, o in zip(paths, offsets):
        rk.catenary(mb, p, 0.0, length, zf=lambda s: rk.DECK_Z, side=side_of(o), reach=rk.DECK_HALF - 0.13, foot=False)


def el_bridge(name, offsets, kind):
    """50 m of track 8 m up: 'girder' (concrete deck, wall pier), 'arch'
    (masonry viaduct) or 'truss' (steel through truss, open deck)."""
    def build(col):
        mb = MB()
        h = rk.STRAIGHT_L / 2
        L = 2 * h
        paths = [Path.straight((-h, o), (h, o)) for o in offsets]
        runs = [(p, 0.0, L) for p in paths]
        uL, uR = max(offsets) + rk.DECK_HALF, min(offsets) - rk.DECK_HALF
        mid = (uL + uR) / 2.0
        if kind == 'truss':
            pl = Plan(xf=lift(rk.DECK_Z), skirt=0.5, skirt_mat='Steel', soffit='Steel')
            for p in paths:
                rk.strip(pl, p, 0.0, L, -rk.DECK_HALF - 0.3, rk.DECK_HALF + 0.3, 'Steel')
            rk.lay_tracks(pl, runs, bed=None)
        else:
            stone = kind == 'arch'
            pl = Plan(xf=lift(rk.DECK_Z), skirt=rk.ARCH_DECK if stone else rk.DECK_DEPTH,
                      skirt_mat='Stone' if stone else 'Concrete', soffit=None if stone else 'Concrete')
            rk.lay_deck(pl, runs, mat='Stone' if stone else 'Concrete')
        pl.port((-h, -WIDE), (-h, WIDE))
        pl.port((h, -WIDE), (h, WIDE))
        pl.build(mb)
        if kind == 'girder':
            rk.pier(mb, (0.0, mid), (0.0, 1.0), (uL - uR) / 2 - 0.5, rk.DECK_Z - rk.DECK_DEPTH, 0.0)
            _deck_cat(mb, paths, offsets, L)
        elif kind == 'arch':
            rk.arches(mb, lambda s, u, v: (s - h, u, rk.DECK_Z + v), 0.0, L, uL, uR, -rk.ARCH_DECK, lambda x, y: 0.0,
                      span=L / 3.0)
            _deck_cat(mb, paths, offsets, L)
        else:
            half = (uL - uR) / 2 + 0.3
            rk.truss(mb, lambda s, u, v: (s - h, mid + u, rk.DECK_Z + v), 0.0, L, half)
            for p in paths:
                rk.catenary(mb, p, 0.0, L, zf=lambda s: rk.DECK_Z, masts=False, span=L)
        return mb.finish(name, col, [port('a', (-h, 0, rk.DECK_Z), 180, sec_name(offsets)),
                                     port('b', (h, 0, rk.DECK_Z), 0, sec_name(offsets))])
    return build


# ---------------- stations ----------------
def build_station_side(col):
    """50 m of double track between two side platforms with roofs; the
    catenary hangs from a gantry behind the platforms."""
    mb = MB()
    h = rk.STRAIGHT_L / 2
    L = 2 * h
    c = Path.straight((-h, 0.0), (h, 0.0))
    paths = [rk.offset_path(c, o) for o in (SP, -SP)]
    e = SP + rk.PLAT_EDGE
    pl = Plan(skirt=0.0)
    for p in paths:
        rk.lay_bed(pl, p, 0.0, L)
    for sg in (1.0, -1.0):
        rk.lay_platform(pl, c, 0.0, L, sg * e, sg * (e + rk.PLAT_SIDE_W))
    rk.lay_tracks(pl, [(p, 0.0, L) for p in paths], bed=None)
    pl.port((-h, -WIDE), (-h, WIDE))
    pl.port((h, -WIDE), (h, WIDE))
    pl.build(mb)
    rk.shoulders(mb, pl)
    for sg in (1.0, -1.0):
        rk.canopy(mb, c, 4.0, L - 4.0, sg * (e + 0.7), sg * (e + rk.PLAT_SIDE_W - 0.2))
    back = e + rk.PLAT_SIDE_W + 0.45
    rk.portal(mb, (0.0, back, 0.0), (0.0, -back, 0.0), tracks=[(0.0, SP, 0.0), (0.0, -SP, 0.0)])
    for p in paths:
        rk.catenary(mb, p, 0.0, L, masts=False, span=L)
    return mb.finish('RR_Station_Side', col, [port('a', (-h, 0), 180, 'double'), port('b', (h, 0), 0, 'double')])


def build_station_island(col):
    """50 m of an island platform (8 m, roofed) between two tracks."""
    mb = MB()
    h = rk.STRAIGHT_L / 2
    L = 2 * h
    c = Path.straight((-h, 0.0), (h, 0.0))
    o = rk.PLAT_ISLAND_W / 2 + rk.PLAT_EDGE
    paths = [rk.offset_path(c, o), rk.offset_path(c, -o)]
    pl = Plan(skirt=0.0)
    for p in paths:
        rk.lay_bed(pl, p, 0.0, L)
    for sg in (1.0, -1.0):
        rk.lay_platform(pl, c, 0.0, L, sg * rk.PLAT_ISLAND_W / 2, 0.0)
    rk.lay_tracks(pl, [(p, 0.0, L) for p in paths], bed=None)
    pl.port((-h, -WIDE), (-h, WIDE))
    pl.port((h, -WIDE), (h, WIDE))
    pl.build(mb)
    rk.shoulders(mb, pl)
    rk.canopy(mb, c, 4.0, L - 4.0, -rk.PLAT_ISLAND_W / 2 + 0.7, rk.PLAT_ISLAND_W / 2 - 0.7)
    for p, sd in zip(paths, (1, -1)):
        rk.catenary(mb, p, 0.0, L, side=sd)
    return mb.finish('RR_Station_Island', col, [port('a_l', (-h, o), 180, 'single'), port('a_r', (-h, -o), 180, 'single'),
                                                port('b_l', (h, o), 0, 'single'), port('b_r', (h, -o), 0, 'single')])


def facade(mb, o, d, width, height, floors=2, doors=(), base=0.6):
    """Wall drawn as an upright plan: windows and doors are recessed regions.
    o = lower left corner seen from outside, d = unit vector to the right."""
    n = (d[1], -d[0])
    pl = Plan(xf=lambda x, y, z: (o[0] + d[0] * x + n[0] * z, o[1] + d[1] * x + n[1] * z, o[2] + y), skirt=0.0)
    pl.poly([(0, 0), (width, 0), (width, height), (0, height)], 'Wall')
    pl.poly([(0, 0), (width, 0), (width, base), (0, base)], 'WallBase', 0.04)
    fh = height / floors
    k = max(1, int((width - 1.2) / 2.6))
    pitch = width / k
    for f in range(floors):
        for i in range(k):
            xc = (i + 0.5) * pitch
            if f == 0 and any(abs(xc - dx) < pitch * 0.5 for dx in doors):
                pl.poly([(xc - 0.9, 0.0), (xc + 0.9, 0.0), (xc + 0.9, 2.5), (xc - 0.9, 2.5)], 'Door', -0.10)
                continue
            z0 = f * fh + 1.0
            pl.poly([(xc - 0.55, z0), (xc + 0.55, z0), (xc + 0.55, z0 + 1.5), (xc - 0.55, z0 + 1.5)], 'Glass', -0.10)
    pl.build(mb)


def build_station_building(col):
    """Generic station building: two floors, gable roof, a roof over the
    platform side (-Y). 24 x 10 m, the platform side on the X axis."""
    mb = MB()
    W, D, H, R = 24.0, 10.0, 7.0, 3.2
    x0, x1, y0, y1 = -W / 2, W / 2, 0.0, D
    facade(mb, (x0, y0, 0.0), (1.0, 0.0), W, H, doors=(W / 2 - 4.0, W / 2 + 4.0))
    facade(mb, (x1, y0, 0.0), (0.0, 1.0), D, H)
    facade(mb, (x1, y1, 0.0), (-1.0, 0.0), W, H, doors=(W / 2,))
    facade(mb, (x0, y1, 0.0), (0.0, -1.0), D, H)
    ov = 0.7
    ym = (y0 + y1) / 2
    e = H - ov * R / (D / 2)                           # eaves height at the overhang
    up = (0.0, ym, H + R + 20.0)
    for ya, yb in ((y0 - ov, ym), (y1 + ov, ym)):
        kit._face_to(mb, [(x0 - ov, ya, e), (x1 + ov, ya, e), (x1 + ov, yb, H + R), (x0 - ov, yb, H + R)], 'RoofTile', up)
        kit._face_to(mb, [(x0 - ov, ya, e), (x1 + ov, ya, e), (x1 + ov, yb, H + R), (x0 - ov, yb, H + R)], 'Wall',
                     (0.0, ym, -20.0))
    for x, sg in ((x0, -1.0), (x1, 1.0)):
        kit._face_to(mb, [(x, y0, H), (x, y1, H), (x, ym, H + R)], 'Wall', (x + sg * 20.0, ym, H))
    rk.slab(mb, [(x0 + 1.0, -4.0), (x1 - 1.0, -4.0), (x1 - 1.0, 0.0), (x0 + 1.0, 0.0)], 3.6, 0.2, 'Roof')
    for k in range(5):
        x = x0 + 1.4 + (W - 2.8) * k / 4
        rk.column(mb, (x, -3.7, 0.0), 3.42, 0.09, 'MetalDark')
    return mb.finish('RR_Station_Building', col)


def build_shelter(col):
    """Waiting shelter for a platform: glass back and sides, flat roof."""
    mb = MB()
    mb.box(-2.5, 2.5, 0.75, 0.80, 0.0, 2.3, 'Glass', bottom=True)
    for x in (-2.5, 2.45):
        mb.box(x, x + 0.05, -0.6, 0.75, 0.0, 2.3, 'Glass', bottom=True)
    for x in (-2.5, 0.0, 2.5):
        rk.column(mb, (x, 0.78, 0.0), 2.35, 0.05, 'MetalDark')
    rk.slab(mb, [(-2.8, -0.9), (2.8, -0.9), (2.8, 1.0), (-2.8, 1.0)], 2.5, 0.12, 'Roof')
    mb.box(-2.0, 2.0, 0.25, 0.65, 0.42, 0.48, 'MetalDark', bottom=True)
    return mb.finish('RR_Platform_Shelter', col)


# ---------------- props ----------------
def prop(name, fn):
    def build(col):
        mb = MB()
        fn(mb)
        return mb.finish(name, col)
    return build


PROPS = [
    prop('RR_Catenary_Mast', lambda mb: rk.mast(mb, (0.0, rk.MAST_OFF, 0.0), (0.0, -1.0))),
    prop('RR_Catenary_End_Post', lambda mb: rk.anchor_post(mb, (0.0, 0.0, 0.0), (1.0, 0.0))),
    prop('RR_Catenary_Portal_2', lambda mb: rk.portal(mb, (0.0, SP + 3.2, 0.0), (0.0, -SP - 3.2, 0.0),
                                                      tracks=[(0.0, SP, 0.0), (0.0, -SP, 0.0)])),
    prop('RR_Catenary_Portal_4', lambda mb: rk.portal(mb, (0.0, 3 * SP + 3.2, 0.0), (0.0, -3 * SP - 3.2, 0.0),
                                                      tracks=[(0.0, k * SP, 0.0) for k in (3, 1, -1, -3)])),
    prop('RR_Signal_Main', lambda mb: rk.signal_main(mb, (0.0, 0.0, 0.0), (1.0, 0.0))),
    prop('RR_Signal_Dwarf', lambda mb: rk.signal_dwarf(mb, (0.0, 0.0, 0.0), (1.0, 0.0))),
    prop('RR_Switch_Motor', lambda mb: rk.switch_motor(mb, (0.0, 0.0, 0.0), (1.0, 0.0))),
    prop('RR_Relay_Cabinet', lambda mb: rk.cabinet(mb, (0.0, 0.0, 0.0), (1.0, 0.0))),
    prop('RR_Barrier', lambda mb: rk.barrier(mb, (0.0, 0.0, 0.0), (1.0, 0.0), up=False)),
]


# ---------------- checks ----------------
def zfight_report(ob, near=0.02):
    """Triangles with another, parallel face of the same object directly
    over / under their centroid: 'same' = facing the same way within `near`
    metres, 'back' = back to back within 1 mm. Both must be 0."""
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
ONE, TWO = (0.0,), (SP, -SP)
BUILDERS = [
    el_straight('RR_Straight_Single', ONE), el_straight('RR_Straight_Double', TWO),
    el_straight('RR_Straight_Single_Plain', ONE, cat=False),
    el_curve('RR_Curve_Single_R300', ONE, 300.0, 15.0), el_curve('RR_Curve_Double_R300', TWO, 300.0, 15.0),
    el_curve('RR_Curve_Single_R190', ONE, 190.0, 30.0), el_curve('RR_Curve_Double_R600', TWO, 600.0, 7.5),
    el_switch('RR_Switch_L_300', rk.EW_300, 1), el_switch('RR_Switch_R_300', rk.EW_300, -1),
    el_switch('RR_Switch_L_185', rk.EW_185, 1), el_switch('RR_Switch_R_185', rk.EW_185, -1),
    el_switch('RR_Switch_L_500', rk.EW_500, 1), el_switch('RR_Switch_R_500', rk.EW_500, -1),
    el_crossover('RR_Crossover_L', (1,)), el_crossover('RR_Crossover_R', (-1,)), el_crossover('RR_Crossover_Scissors', (1, -1)),
    el_diamond('RR_Diamond', 0), el_diamond('RR_Double_Slip', 2),
    build_buffer_stop, build_level_crossing,
    el_tunnel('RR_Tunnel_Single', ONE), el_tunnel('RR_Tunnel_Double', TWO),
    el_tunnel('RR_Tunnel_Portal_Single', ONE, portal=True), el_tunnel('RR_Tunnel_Portal_Double', TWO, portal=True),
    el_bridge('RR_Bridge_Single', ONE, 'girder'), el_bridge('RR_Bridge_Double', TWO, 'girder'),
    el_bridge('RR_Viaduct_Single', ONE, 'arch'), el_bridge('RR_Viaduct_Double', TWO, 'arch'),
    el_bridge('RR_Bridge_Truss_Single', ONE, 'truss'), el_bridge('RR_Bridge_Truss_Double', TWO, 'truss'),
    build_station_side, build_station_island, build_station_building, build_shelter,
] + PROPS


def export_glbs(obs):
    made = []
    for ob in obs:
        bpy.ops.object.select_all(action='DESELECT')
        ob.select_set(True)
        bpy.context.view_layer.objects.active = ob
        path = os.path.join(GLB_DIR, ob.name + '.glb')
        bpy.ops.export_scene.gltf(filepath=path, use_selection=True, export_format='GLB', export_apply=True,
                                  export_extras=True)
        made.append(os.path.basename(path))
    return made


def write_manifest(obs):
    elements = {}
    for ob in obs:
        xs = [v.co.x for v in ob.data.vertices]
        ys = [v.co.y for v in ob.data.vertices]
        zs = [v.co.z for v in ob.data.vertices]
        elements[ob.name] = {
            'glb': 'glb/' + ob.name + '.glb',
            'bounds': [[round(min(xs), 3), round(min(ys), 3), round(min(zs), 3)],
                       [round(max(xs), 3), round(max(ys), 3), round(max(zs), 3)]],
            'ports': json.loads(ob['railkit_ports']),
        }
    doc = {
        'frame': 'Blender: metres, Z up, Z = 0 is the sleeper top, heading in degrees CCW from +X; '
                 'the GLBs are Y up (glTF), so x, y, z here is x, z, -y there',
        'sections': {'single': {'tracks': [0.0]}, 'double': {'tracks': [SP, -SP]}, 'main': {'road': 7.0}},
        'dimensions': {k: getattr(rk, k) for k in (
            'GAUGE', 'RAIL_H', 'SLEEPER_L', 'SLEEPER_PITCH', 'BED_HALF', 'TRACK_SPACING', 'WIRE_Z', 'MAST_OFF', 'MAST_SPAN',
            'PLAT_Z', 'PLAT_EDGE', 'TUN_HALF', 'TUN_WALL_H', 'TUN_RISE', 'DECK_HALF', 'DECK_Z')},
        'turnouts': {'EW_300': rk.EW_300, 'EW_185': rk.EW_185, 'EW_500': rk.EW_500},
        'elements': elements,
    }
    with open(MANIFEST_PATH, 'w') as fh:
        json.dump(doc, fh, indent=1)
        fh.write('\n')


def layout_grid(obs, gap=12.0, max_row=420.0):
    x, row_y, row_h = 0.0, 0.0, 0.0
    for ob in obs:
        xs = [v.co.x for v in ob.data.vertices]
        ys = [v.co.y for v in ob.data.vertices]
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        cx, cy = (max(xs) + min(xs)) / 2.0, (max(ys) + min(ys)) / 2.0
        if x > 0.0 and x + w > max_row:
            x, row_y = 0.0, row_y + row_h + gap
            row_h = 0.0
        ob.location = (x + w / 2.0 - cx, row_y + h / 2.0 - cy, 0.0)
        x += w + gap
        row_h = max(row_h, h)


def main():
    os.makedirs(GLB_DIR, exist_ok=True)
    cube = bpy.data.objects.get('Cube')
    if cube is not None:
        bpy.data.objects.remove(cube, do_unlink=True)
    wipe('RR_Elements')
    col = get_col('RR_Elements')
    only = globals().get('RAILKIT_ONLY')
    obs = []
    for fn in BUILDERS:
        ob = fn(col)
        if only and ob.name not in only:
            me = ob.data
            bpy.data.objects.remove(ob, do_unlink=True)
            bpy.data.meshes.remove(me)
            continue
        obs.append(ob)
    checks = {ob.name: zfight_report(ob) for ob in obs}
    glbs = export_glbs(obs) if not globals().get('RAILKIT_NO_EXPORT') else []
    if not globals().get('RAILKIT_NO_EXPORT'):
        write_manifest(obs)
    layout_grid(obs)
    if not globals().get('RAILKIT_NO_SAVE'):
        bpy.ops.wm.save_as_mainfile(filepath=BLEND_PATH)
    return {
        'elements': len(obs),
        'names': [ob.name for ob in obs],
        'glb_count': len(glbs),
        'blend': BLEND_PATH,
        'zfight': {k: v for k, v in checks.items() if v['same'] or v['back']},
        'tris': {k: v['tris'] for k, v in checks.items()},
    }


result = main()
