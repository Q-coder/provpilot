#!/usr/bin/env python3
"""Stylized low poly SBB coach (Einheitswagen IV, 1st class) for the Re 4/4.

Built in Blender from numbers, after the image-to-3D model gery made with
3daistudio.com (a 1.4 M polygon scan-like mesh with a baked texture): its
layout (ten windows between two door ends, the dark window band over a white
body, the yellow 1st class line under the roof, the red logo panel, ribbed
grey roof, gangway and buffers at the ends, two bogies) and its colours,
at the real coach's size (26.4 m over buffers, 2.82 m wide, 4.05 m high,
bogie centres 19 m apart). The sides are upright kit plans, so the windows
and doors are recessed regions of one surface.

Frame: metres, length along Y, Z up, Z = 0 is the RAIL TOP, the origin under
the coach's middle. The GLB (Y up) then has the length along Z, like the
locomotive's node (+Z nose).

Run in the GUI (blender-mcp): set KIT_DIR and WAGON_OUT, exec this file.
Run headless:  blender --background --python generate_wagon.py
"""
import bpy, bmesh, importlib, math, os, sys

KIT_DIR = (globals().get('KIT_DIR')
           or (os.path.dirname(os.path.abspath(__file__)) if '__file__' in globals()
               else os.path.join(os.getcwd(), 'scripts', 'rail_kit')))
for _p in (KIT_DIR, os.path.normpath(os.path.join(KIT_DIR, '..', 'road_kit'))):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import kit
import railkit as rk
importlib.reload(kit)
importlib.reload(rk)
from kit import Plan, _face_to

OUT = (globals().get('WAGON_OUT')
       or os.path.normpath(os.path.join(KIT_DIR, '..', '..', 'provpilot', 'aircraft', 're44', 'model', 'ew4.glb')))

# ---------------- dimensions ----------------
L_BODY = 26.0            # body; 26.4 over the buffers
HALF_W = 1.41
Z_SILL = 0.95            # lower edge of the body
Z_EAVES = 3.35
Z_ROOF = 4.05
Z_BAND0, Z_BAND1 = 2.05, 3.13     # dark window band
Z_LINE1 = 3.21                    # yellow 1st class line above it
WIN_N, WIN_W, WIN_PITCH = 10, 1.50, 2.06
WIN_Z0, WIN_Z1 = 2.22, 3.02
DOOR_Y, DOOR_W = 11.95, 0.85      # door centre from the middle, width
BOGIE_Y, AXLE = 9.5, 1.25         # bogie centre, axle from it
WHEEL_R = 0.46

MATS = {
    'CoachWhite':  ((0.78, 0.80, 0.80, 1), 0.55, 0.0),
    'CoachDark':   ((0.085, 0.115, 0.11, 1), 0.55, 0.0),
    'CoachYellow': ((0.85, 0.62, 0.04, 1), 0.55, 0.0),
    'CoachRed':    ((0.72, 0.04, 0.04, 1), 0.55, 0.0),
    'CoachRoof':   ((0.20, 0.23, 0.25, 1), 0.75, 0.1),
    'CoachRib':    ((0.14, 0.16, 0.18, 1), 0.75, 0.1),
    'CoachGlass':  ((0.03, 0.045, 0.05, 1), 0.12, 0.3),
    'CoachUnder':  ((0.045, 0.045, 0.05, 1), 0.85, 0.0),
    'CoachWheel':  ((0.16, 0.16, 0.17, 1), 0.45, 0.8),
    'CoachRubber': ((0.025, 0.025, 0.03, 1), 0.95, 0.0),
}


def get_mat(name):
    m = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    m.use_nodes = True
    bsdf = m.node_tree.nodes.get('Principled BSDF')
    if bsdf:
        col, rough, metal = MATS[name]
        bsdf.inputs['Base Color'].default_value = col
        bsdf.inputs['Roughness'].default_value = rough
        bsdf.inputs['Metallic'].default_value = metal
    return m


class MB(kit.Sink):
    def __init__(self):
        self.bm = bmesh.new()
        self.mats = []

    def face(self, pts, mat, uvs=None):
        try:
            f = self.bm.faces.new([self.bm.verts.new(p) for p in pts])
        except ValueError:
            return
        if mat not in self.mats:
            self.mats.append(mat)
        f.material_index = self.mats.index(mat)

    def finish(self, name):
        bm = self.bm
        bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=1e-4)
        bmesh.ops.dissolve_degenerate(bm, dist=1e-5, edges=bm.edges[:])
        bmesh.ops.dissolve_limit(bm, angle_limit=math.radians(0.1), verts=bm.verts[:], edges=bm.edges[:], delimit={'MATERIAL'})
        me = bpy.data.meshes.new(name)
        bm.to_mesh(me)
        bm.free()
        for mn in self.mats:
            me.materials.append(get_mat(mn))
        me.polygons.foreach_set('use_smooth', [True] * len(me.polygons))
        me.set_sharp_from_angle(angle=math.radians(40.0))
        me.update()
        old = bpy.data.objects.get(name)
        if old is not None:
            om = old.data
            bpy.data.objects.remove(old, do_unlink=True)
            if om.users == 0:
                bpy.data.meshes.remove(om)
        ob = bpy.data.objects.new(name, me)
        col = bpy.data.collections.get('Rolling_Stock')
        if col is None:
            col = bpy.data.collections.new('Rolling_Stock')
            bpy.context.scene.collection.children.link(col)
        col.objects.link(ob)
        return ob


def side(mb, sg):
    """One side wall as an upright plan: x along the coach, y up, z outwards."""
    h = L_BODY / 2
    pl = Plan(xf=lambda x, y, z: (sg * (HALF_W + z), sg * x, y), skirt=0.0)
    R = lambda x0, x1, y0, y1, mat, z=0.0: pl.poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], mat, z)   # noqa: E731
    R(-h, h, Z_SILL, Z_EAVES, 'CoachWhite')
    R(-h, h, Z_BAND0, Z_BAND1, 'CoachDark')
    R(-h, h, Z_BAND1, Z_LINE1, 'CoachYellow')
    R(-h, h, Z_SILL, Z_SILL + 0.10, 'CoachDark')                       # sole bar
    x0 = -(WIN_N - 1) * WIN_PITCH / 2
    for i in range(WIN_N):
        xc = x0 + i * WIN_PITCH
        R(xc - WIN_W / 2 - 0.06, xc + WIN_W / 2 + 0.06, WIN_Z0 - 0.06, WIN_Z1 + 0.06, 'CoachRubber', -0.02)
        R(xc - WIN_W / 2, xc + WIN_W / 2, WIN_Z0, WIN_Z1, 'CoachGlass', -0.05)
    for e in (1.0, -1.0):                                              # a door at each end
        xc = e * DOOR_Y
        R(xc - DOOR_W / 2, xc + DOOR_W / 2, Z_SILL + 0.02, Z_BAND1, 'CoachDark', -0.06)
        R(xc - 0.22, xc + 0.22, 2.25, 2.95, 'CoachGlass', -0.09)
        R(xc - DOOR_W / 2 - 0.05, xc + DOOR_W / 2 + 0.05, Z_SILL - 0.28, Z_SILL + 0.02, 'CoachUnder', 0.10)   # step
        R(xc - e * 1.15 - 0.3, xc - e * 1.15 + 0.3, 2.3, 2.9, 'CoachGlass', -0.05)    # the vestibule's small window
    R(-7.4, -6.3, 1.32, 1.82, 'CoachRed', 0.004)                       # logo panel
    for k in range(3):                                                 # the lettering, as three bars
        R(-6.1 + k * 0.72, -5.55 + k * 0.72, 1.45, 1.70, 'CoachDark', 0.004)
    pl.build(mb)


def roof(mb):
    """Elliptic roof with ribs: a strip every 15 degrees, darker rib strips."""
    h = L_BODY / 2
    prof = []
    for k in range(13):
        a = math.radians(15.0 * k)
        prof.append((HALF_W * math.cos(a), Z_EAVES + (Z_ROOF - Z_EAVES) * math.sin(a) ** 0.85))
    up = (0.0, 0.0, 30.0)
    for k in range(12):
        (xa, za), (xb, zb) = prof[k], prof[k + 1]
        _face_to(mb, [(xa, -h, za), (xa, h, za), (xb, h, zb), (xb, -h, zb)], 'CoachRib' if k % 2 else 'CoachRoof', up)
    for e in (1.0, -1.0):                                              # the ends: body section and roof segment
        out = (0.0, e * 60.0, 2.0)
        _face_to(mb, [(-HALF_W, e * h, Z_SILL), (HALF_W, e * h, Z_SILL), (HALF_W, e * h, Z_EAVES), (-HALF_W, e * h, Z_EAVES)], 'CoachDark', out)
        _face_to(mb, [(x, e * h, z) for x, z in prof], 'CoachDark', out)
        # gangway: a rubber frame around the passage, and the buffers
        y0, y1 = e * h, e * (h + 0.22)
        for xa, xb, za, zb in ((-0.72, -0.55, 1.05, 3.15), (0.55, 0.72, 1.05, 3.15), (-0.72, 0.72, 3.0, 3.15), (-0.72, 0.72, 1.05, 1.2)):
            mb.box(xa, xb, min(y0, y1), max(y0, y1), za, zb, 'CoachRubber', bottom=True)
        mb.box(-0.55, 0.55, min(y0, e * (h + 0.03)), max(y0, e * (h + 0.03)), 1.2, 3.0, 'CoachUnder', bottom=True)
        for sx in (-0.875, 0.875):
            rk.beam(mb, (sx, e * (h - 0.05), 1.06), (sx, e * (h + 0.34), 1.06), 0.16, 'CoachUnder')
            pts = [(sx + 0.24 * math.cos(math.radians(a)), e * (h + 0.34), 1.06 + 0.2 * math.sin(math.radians(a))) for a in range(0, 360, 45)]
            _face_to(mb, pts, 'CoachWheel', out)
            _face_to(mb, [(p[0], e * (h + 0.30), p[2]) for p in pts], 'CoachWheel', (0.0, 0.0, 1.0))
    _face_to(mb, [(-HALF_W, -h, Z_SILL), (HALF_W, -h, Z_SILL), (HALF_W, h, Z_SILL), (-HALF_W, h, Z_SILL)], 'CoachUnder', (0.0, 0.0, -30.0))


def running_gear(mb):
    mb.box(-1.15, 1.15, -6.3, 6.3, 0.52, Z_SILL, 'CoachUnder', top=False, bottom=True)        # equipment boxes
    for e in (1.0, -1.0):
        yc = e * BOGIE_Y
        mb.box(-1.18, 1.18, yc - 1.75, yc + 1.75, 0.50, 0.72, 'CoachUnder', bottom=True)     # bogie frame
        mb.box(-0.5, 0.5, yc - 0.45, yc + 0.45, 0.72, Z_SILL, 'CoachUnder', top=False)       # bolster
        for a in (-AXLE, AXLE):
            ya = yc + a
            rk.beam(mb, (-0.86, ya, WHEEL_R), (0.86, ya, WHEEL_R), 0.14, 'CoachUnder')        # axle
            for sx in (-1.0, 1.0):
                x0, x1 = sx * (rk.GAUGE / 2 + 0.0), sx * (rk.GAUGE / 2 + 0.13)
                ring0 = [(x0, ya + WHEEL_R * math.cos(math.radians(t)), WHEEL_R + WHEEL_R * math.sin(math.radians(t))) for t in range(0, 360, 30)]
                ring1 = [(x1, p[1], p[2]) for p in ring0]
                c = ((x0 + x1) / 2, ya, WHEEL_R)
                for k in range(12):
                    k2 = (k + 1) % 12
                    _face_to(mb, [ring0[k], ring0[k2], ring1[k2], ring1[k]], 'CoachWheel', c, toward=False)
                _face_to(mb, ring0, 'CoachWheel', c, toward=False)
                _face_to(mb, ring1, 'CoachWheel', c, toward=False)


def main():
    mb = MB()
    side(mb, 1.0)
    side(mb, -1.0)
    roof(mb)
    running_gear(mb)
    ob = mb.finish('SBB_EW4_Coach')
    tris = sum(len(p.vertices) - 2 for p in ob.data.polygons)
    made = ''
    if not globals().get('WAGON_NO_EXPORT'):
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        bpy.ops.object.select_all(action='DESELECT')
        ob.select_set(True)
        bpy.context.view_layer.objects.active = ob
        bpy.ops.export_scene.gltf(filepath=OUT, use_selection=True, export_format='GLB', export_apply=True)
        made = OUT
    zs = [v.co.z for v in ob.data.vertices]
    ys = [v.co.y for v in ob.data.vertices]
    return {'object': ob.name, 'triangles': tris, 'glb': made, 'length_m': round(max(ys) - min(ys), 2), 'height_m': round(max(zs), 2),
            'lowest_m': round(min(zs), 3)}


result = main()
