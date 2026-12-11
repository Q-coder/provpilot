"""Shared parts of the rolling stock generators (generate_wagon.py,
generate_dpz.py): the Blender mesh sink, roof, end walls, gangways, buffers,
bogies, pantograph and the GLB export.

Frame of every vehicle: metres, length along Y, Z up, Z = 0 is the RAIL TOP,
the origin under the vehicle's middle. The GLB (Y up) then has the length
along Z; Blender -Y is the GLB's +Z, the vehicle's front in the simulator.
"""
import bpy, bmesh, math
import kit
import railkit as rk
from kit import _face_to

COLLECTION = 'Rolling_Stock'


class MB(kit.Sink):
    """Faces into a bmesh; materials from a palette {name: (rgba, rough, metal)}."""

    def __init__(self, palette):
        self.bm = bmesh.new()
        self.mats = []
        self.palette = palette

    def get_mat(self, name):
        m = bpy.data.materials.get(name) or bpy.data.materials.new(name)
        m.use_nodes = True
        m.diffuse_color = self.palette[name][0]                    # the viewport's solid shading
        bsdf = m.node_tree.nodes.get('Principled BSDF')
        if bsdf:
            col, rough, metal = self.palette[name][:3]
            bsdf.inputs['Base Color'].default_value = col
            bsdf.inputs['Roughness'].default_value = rough
            bsdf.inputs['Metallic'].default_value = metal
            if len(self.palette[name]) > 3:                       # a lamp: self-lit
                bsdf.inputs['Emission Color'].default_value = col
                bsdf.inputs['Emission Strength'].default_value = self.palette[name][3]
        return m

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
            me.materials.append(self.get_mat(mn))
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
        col = bpy.data.collections.get(COLLECTION)
        if col is None:
            col = bpy.data.collections.new(COLLECTION)
            bpy.context.scene.collection.children.link(col)
        col.objects.link(ob)
        return ob


def side_plan(sg, half_w):
    """An upright plan for one side wall (sg = +1 / -1), drawn in vehicle
    terms: P([(y, z)], material, depth) and R(y0, y1, z0, z1, material,
    depth) with y along the vehicle, so both sides carry a feature at the
    same place. Build the returned plan into the sink when done."""
    pl = kit.Plan(xf=lambda x, y, z: (sg * (half_w + z), sg * x, y), skirt=0.0)

    def P(pts, mat, d=0.0):
        pl.poly([(sg * y, z) for y, z in pts], mat, d)

    def R(y0, y1, z0, z1, mat, d=0.0):
        P([(y0, z0), (y1, z0), (y1, z1), (y0, z1)], mat, d)
    return pl, P, R


def loft(mb, rings, mats, under=None):
    """Skin between cross-sections. A ring is (y, [(x, z)]) with the same
    point count; mats[i][k] is the material of the quad between ring i and
    i + 1 on the ring's edge k. `under` closes the open bottom."""
    for i in range(len(rings) - 1):
        (ya, a), (yb, b) = rings[i], rings[i + 1]
        c = (0.0, (ya + yb) / 2, sum(z for _x, z in a) / len(a))
        for k in range(len(a) - 1):
            _face_to(mb, [(a[k][0], ya, a[k][1]), (b[k][0], yb, b[k][1]), (b[k + 1][0], yb, b[k + 1][1]), (a[k + 1][0], ya, a[k + 1][1])],
                     mats[i][k], c, toward=False)
        if under:
            _face_to(mb, [(a[0][0], ya, a[0][1]), (b[0][0], yb, b[0][1]), (b[-1][0], yb, b[-1][1]), (a[-1][0], ya, a[-1][1])], under, (c[0], c[1], -60.0))


def roof_profile(half_w, z_eaves, z_roof, n=12):
    """Half ellipse from the right eaves (+x) over the top to the left."""
    return [(half_w * math.cos(math.pi * k / n), z_eaves + (z_roof - z_eaves) * max(0.0, math.sin(math.pi * k / n)) ** 0.85)
            for k in range(n + 1)]


def roof(mb, y0, y1, prof, mat, rib=None):
    """Roof strips along the vehicle; every second one in `rib`."""
    up = (0.0, (y0 + y1) / 2, 60.0)
    for k in range(len(prof) - 1):
        (xa, za), (xb, zb) = prof[k], prof[k + 1]
        _face_to(mb, [(xa, y0, za), (xa, y1, za), (xb, y1, zb), (xb, y0, zb)], rib if (rib and k % 2) else mat, up)


def end_wall(mb, e, h, half_w, z0, z_eaves, prof, mat):
    """Flat end at y = e * h: the body section and the roof segment."""
    out = (0.0, e * (h + 60.0), 2.0)
    _face_to(mb, [(-half_w, e * h, z0), (half_w, e * h, z0), (half_w, e * h, z_eaves), (-half_w, e * h, z_eaves)], mat, out)
    _face_to(mb, [(x, e * h, z) for x, z in prof], mat, out)


def gangway(mb, e, h, rubber, inner, z0=1.05, z1=3.15, depth=0.22):
    """A rubber frame around the passage."""
    y0, y1 = e * h, e * (h + depth)
    for xa, xb, za, zb in ((-0.72, -0.55, z0, z1), (0.55, 0.72, z0, z1), (-0.72, 0.72, z1 - 0.15, z1), (-0.72, 0.72, z0, z0 + 0.15)):
        mb.box(xa, xb, min(y0, y1), max(y0, y1), za, zb, rubber, bottom=True)
    mb.box(-0.55, 0.55, min(y0, e * (h + 0.03)), max(y0, e * (h + 0.03)), z0 + 0.15, z1 - 0.15, inner, bottom=True)


def buffers(mb, e, y, stem, disc, z=1.06, reach=0.34):
    """Two buffers from the plane y = e * y outwards."""
    out = (0.0, e * (y + 60.0), z)
    for sx in (-0.875, 0.875):
        rk.beam(mb, (sx, e * (y - 0.05), z), (sx, e * (y + reach), z), 0.16, stem)
        pts = [(sx + 0.24 * math.cos(math.radians(a)), e * (y + reach), z + 0.2 * math.sin(math.radians(a))) for a in range(0, 360, 45)]
        _face_to(mb, pts, disc, out)
        _face_to(mb, [(p[0], e * (y + reach - 0.04), p[2]) for p in pts], disc, (0.0, 0.0, z))


def wheelset(mb, ya, r, wheel, axle):
    rk.beam(mb, (-0.86, ya, r), (0.86, ya, r), 0.14, axle)
    for sx in (-1.0, 1.0):
        x0, x1 = sx * rk.GAUGE / 2, sx * (rk.GAUGE / 2 + 0.13)
        ring0 = [(x0, ya + r * math.cos(math.radians(t)), r + r * math.sin(math.radians(t))) for t in range(0, 360, 30)]
        ring1 = [(x1, p[1], p[2]) for p in ring0]
        c = ((x0 + x1) / 2, ya, r)
        for k in range(12):
            k2 = (k + 1) % 12
            _face_to(mb, [ring0[k], ring0[k2], ring1[k2], ring1[k]], wheel, c, toward=False)
        _face_to(mb, ring0, wheel, c, toward=False)
        _face_to(mb, ring1, wheel, c, toward=False)


def bogie(mb, yc, axle, r, z_top, under, wheel, half=None):
    """Frame, bolster and two wheelsets about the pivot at y = yc."""
    half = half if half is not None else axle + r + 0.04
    mb.box(-1.18, 1.18, yc - half, yc + half, r + 0.04, r + 0.26, under, bottom=True)
    mb.box(-0.5, 0.5, yc - 0.45, yc + 0.45, r + 0.26, z_top, under, top=False)
    for a in (-axle, axle):
        wheelset(mb, yc + a, r, wheel, under)


def pantograph(mb, y_base, y_head, z_roof, metal, strip, z_head=5.24):
    """Single-arm pantograph, raised to just under the wire (5.3 m)."""
    y_knee = y_base + (y_base - y_head) * 0.9
    z_knee = z_roof + (z_head - z_roof) * 0.52
    mb.box(-0.55, 0.55, min(y_base, y_knee) - 0.15, max(y_base, y_head) + 0.15, z_roof - 0.05, z_roof + 0.12, metal)
    for sx in (-0.5, 0.5):                                         # insulators
        for y in (min(y_base, y_knee), max(y_base, y_head)):
            mb.box(sx - 0.07, sx + 0.07, y - 0.07, y + 0.07, z_roof - 0.3, z_roof - 0.05, strip, top=False)
    rk.beam(mb, (0.0, y_base, z_roof + 0.12), (0.0, y_knee, z_knee), 0.09, metal)
    rk.beam(mb, (0.0, y_knee, z_knee), (0.0, y_head, z_head - 0.06), 0.07, metal)
    rk.beam(mb, (0.12, y_base + 0.25 * (y_base - y_knee), z_roof + 0.12), (0.12, y_knee, z_knee), 0.04, metal)
    for dy in (-0.16, 0.16):                                       # the head: two collector strips
        rk.beam(mb, (-0.72, y_head + dy, z_head), (0.72, y_head + dy, z_head), 0.06, strip, caps=True)
        for sx in (-1.0, 1.0):
            rk.beam(mb, (sx * 0.72, y_head + dy, z_head), (sx * 0.95, y_head + dy, z_head - 0.22), 0.05, strip)
    rk.beam(mb, (0.0, y_head - 0.16, z_head - 0.06), (0.0, y_head + 0.16, z_head - 0.06), 0.05, metal)


def export_glb(ob, path):
    """One object at the origin -> a GLB."""
    import os
    os.makedirs(os.path.dirname(path), exist_ok=True)
    keep = ob.location.copy()
    ob.location = (0.0, 0.0, 0.0)
    bpy.ops.object.select_all(action='DESELECT')
    ob.select_set(True)
    bpy.context.view_layer.objects.active = ob
    bpy.ops.export_scene.gltf(filepath=path, use_selection=True, export_format='GLB', export_apply=True)
    ob.location = keep
    return path


def stats(ob):
    zs = [v.co.z for v in ob.data.vertices]
    ys = [v.co.y for v in ob.data.vertices]
    xs = [v.co.x for v in ob.data.vertices]
    return {'object': ob.name, 'triangles': sum(len(p.vertices) - 2 for p in ob.data.polygons), 'length_m': round(max(ys) - min(ys), 2),
            'width_m': round(max(xs) - min(xs), 2), 'height_m': round(max(zs), 2), 'lowest_m': round(min(zs), 3)}
