#!/usr/bin/env python3
"""Low poly elevated taxiway edge light (ICAO type, as an L-861T), after the
image-to-3D model gery made: frangible yellow post on a flange, clamp ring,
blue dome. 0.355 m tall, a profile turned in 8 steps, about 200 triangles.

The simulator does not load this file: src/runways.cpp turns the same profile
(Runways::ensure_fixture_mesh) and instances it at every taxiway edge light.
Change the profile in both places. This script is the model to look at.

Run in the GUI (blender-mcp): exec this file (TAXI_LIGHT_OUT = the GLB path).
"""
import bpy, bmesh, math, os

# (radius, height, part of the band BELOW this row): 0 yellow, 1 ring, 2 dome
BODY = [(0.085, 0.0, 0), (0.085, 0.012, 0), (0.030, 0.020, 0), (0.022, 0.032, 0), (0.022, 0.150, 0), (0.046, 0.178, 0), (0.056, 0.200, 0),
        (0.076, 0.200, 1), (0.076, 0.216, 1), (0.062, 0.216, 1)]
DOME = [(0.062, 0.216, 2), (0.067, 0.262, 2), (0.063, 0.305, 2), (0.046, 0.340, 2), (0.000, 0.355, 2)]
MATS = [('TaxiLightYellow', (0.80, 0.55, 0.05, 1), 0.6, 0.0), ('TaxiLightRing', (0.55, 0.56, 0.58, 1), 0.45, 0.7), ('TaxiLightDome', (0.08, 0.20, 0.85, 1), 0.15, 0.0)]
SEG = 8
OUT = globals().get('TAXI_LIGHT_OUT') or os.path.normpath(os.path.join(os.getcwd(), 'scenery', 'airport_kit', 'glb', 'AP_Taxi_Edge_Light.glb'))


def main():
    bm = bmesh.new()
    for prof in (BODY, DOME):
        for (r0, z0, _m0), (r1, z1, m1) in zip(prof, prof[1:]):
            for s in range(SEG):
                a0, a1 = 2 * math.pi * s / SEG, 2 * math.pi * (s + 1) / SEG
                pts = [(r0 * math.cos(a0), r0 * math.sin(a0), z0), (r0 * math.cos(a1), r0 * math.sin(a1), z0),
                       (r1 * math.cos(a1), r1 * math.sin(a1), z1), (r1 * math.cos(a0), r1 * math.sin(a0), z1)]
                uniq = [p for i, p in enumerate(pts) if p not in pts[:i]]
                if len(uniq) >= 3:
                    f = bm.faces.new([bm.verts.new(p) for p in uniq])
                    f.material_index = m1
    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=1e-5)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    me = bpy.data.meshes.new('AP_Taxi_Edge_Light')
    bm.to_mesh(me)
    bm.free()
    for name, col, rough, metal in MATS:
        m = bpy.data.materials.get(name) or bpy.data.materials.new(name)
        m.use_nodes = True
        b = m.node_tree.nodes.get('Principled BSDF')
        b.inputs['Base Color'].default_value = col
        b.inputs['Roughness'].default_value = rough
        b.inputs['Metallic'].default_value = metal
        if name == 'TaxiLightDome':
            b.inputs['Emission Color'].default_value = (0.15, 0.35, 1.0, 1)
            b.inputs['Emission Strength'].default_value = 2.0
        me.materials.append(m)
    me.polygons.foreach_set('use_smooth', [True] * len(me.polygons))
    me.set_sharp_from_angle(angle=math.radians(50.0))
    old = bpy.data.objects.get('AP_Taxi_Edge_Light')
    if old is not None:
        bpy.data.objects.remove(old, do_unlink=True)
    ob = bpy.data.objects.new('AP_Taxi_Edge_Light', me)
    bpy.context.scene.collection.objects.link(ob)
    ob.location = (0.8, 0.0, 0.0)          # beside the reference model
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    bpy.ops.object.select_all(action='DESELECT')
    ob.select_set(True)
    bpy.context.view_layer.objects.active = ob
    loc = ob.location.copy()
    ob.location = (0, 0, 0)
    bpy.ops.export_scene.gltf(filepath=OUT, use_selection=True, export_format='GLB', export_apply=True)
    ob.location = loc
    return {'object': ob.name, 'triangles': sum(len(p.vertices) - 2 for p in me.polygons), 'glb': OUT}


result = main()
