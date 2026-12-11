#!/usr/bin/env python3
"""Stylized low poly DB class 641 diesel railcar (Alstom Coradia A TER).

One vehicle with a cab at each end, built from numbers in the manner of
generate_dpz.py, after a photo of 641 031: traffic red body over a light
grey skirt with a white line, dark window bands between two light grey
doors a side, a yellow 1st class line behind the front cab, grey roof with
equipment, long raked noses with the windscreen reaching into the roof.
Real size: 28.9 m over the couplers, 2.9 m wide, 3.7 m high.

Frame as stock.py: length along Y, Z = 0 the rail top; -Y is the front.

Run in the GUI (blender-mcp): set KIT_DIR (and BR641_OUT), exec this file.
Run headless:  blender --background --python generate_br641.py
"""
import bpy, importlib, math, os, sys

KIT_DIR = (globals().get('KIT_DIR')
           or (os.path.dirname(os.path.abspath(__file__)) if '__file__' in globals()
               else os.path.join(os.getcwd(), 'scripts', 'rail_kit')))
for _p in (KIT_DIR, os.path.normpath(os.path.join(KIT_DIR, '..', 'road_kit'))):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import kit
import railkit as rk
import stock
importlib.reload(kit)
importlib.reload(rk)
importlib.reload(stock)
from kit import Plan, _face_to

OUT = (globals().get('BR641_OUT')
       or os.path.normpath(os.path.join(KIT_DIR, '..', '..', 'provpilot', 'aircraft', 'br641', 'model', 'br641.glb')))

# ---------------- dimensions ----------------
HALF_W = 1.45
H_BODY = 11.6                       # half of the straight body; a nose at each end
Z_BOT, Z_SKIRT, Z_LINE = 0.50, 1.05, 1.12
Z_WAIST = 1.85                      # lower edge of the windows
Z_WIN1 = 2.78
Z_EAVES, Z_ROOF = 3.15, 3.72
ARC = 8                             # roof strips
DOORS = (-4.0, 7.6)                 # door centres
DOOR_W = 1.30
BOGIE_Y, AXLE, WHEEL_R = 9.2, 1.2, 0.42
# The nose: sections from the body's end to the tip:
# (metres out, half width, [bottom, skirt top, waist, eaves], roof top)
NOSE = [
    (0.00, 1.45, (0.50, 1.05, 1.85, 3.15), 3.72),
    (0.45, 1.45, (0.50, 1.05, 1.85, 3.13), 3.66),
    (1.25, 1.40, (0.50, 1.05, 1.85, 3.00), 3.38),      # the windscreen's top
    (2.35, 1.28, (0.50, 1.05, 1.55, 1.85), 1.98),      # its lower edge
    (2.62, 1.16, (0.55, 1.05, 1.28, 1.46), 1.56),      # the tip
]

MATS = {
    'DbRed':    ((0.55, 0.012, 0.012, 1), 0.45, 0.0),
    'DbRedDk':  ((0.33, 0.008, 0.008, 1), 0.60, 0.0),
    'DbGrey':   ((0.46, 0.48, 0.49, 1), 0.50, 0.0),
    'DbWhite':  ((0.74, 0.75, 0.74, 1), 0.50, 0.0),
    'DbYellow': ((0.85, 0.62, 0.04, 1), 0.50, 0.0),
    'DbDark':   ((0.030, 0.034, 0.040, 1), 0.60, 0.0),
    'DbGlass':  ((0.025, 0.035, 0.045, 1), 0.10, 0.3),
    'DbRoof':   ((0.27, 0.29, 0.30, 1), 0.75, 0.1),
    'DbRib':    ((0.20, 0.22, 0.23, 1), 0.75, 0.1),
    'DbUnder':  ((0.045, 0.045, 0.050, 1), 0.85, 0.0),
    'DbWheel':  ((0.16, 0.16, 0.17, 1), 0.45, 0.8),
    'DbLamp':   ((1.0, 0.93, 0.72, 1), 0.30, 0.0, 2.0),
}


def ring(w, zs, zr):
    arc = stock.roof_profile(w, zs[3], zr, ARC)
    return [(w, zs[0]), (w, zs[1]), (w, zs[2])] + arc + [(-w, zs[2]), (-w, zs[1]), (-w, zs[0])]


def nose(mb, e):
    """A cab end at y = e * H_BODY."""
    rings = [(e * (H_BODY + d), ring(w, zs, zr)) for d, w, zs, zr in NOSE]

    def skin(low, mid, roof):
        return ['DbGrey', low, mid] + roof + [mid, low, 'DbGrey']
    red = ['DbRed'] * ARC
    screen = ['DbRed'] + ['DbGlass'] * (ARC - 2) + ['DbRed']
    stock.loft(mb, rings, [
        skin('DbRed', 'DbRed', red),
        skin('DbRed', 'DbGlass', red),             # the cab's side window
        skin('DbRed', 'DbRed', screen),            # the windscreen
        skin('DbWhite', 'DbDark', ['DbDark'] * ARC),
    ], under='DbUnder')
    # the tip: an upright plan with the lamps and the DB sign
    d, w, zs, zr = NOSE[-1]
    pl = Plan(xf=lambda x, y, z: (-e * x, e * (H_BODY + d + z), y), skirt=0.0)
    R = lambda x0, x1, z0, z1, mat, dz=0.0: pl.poly([(x0, z0), (x1, z0), (x1, z1), (x0, z1)], mat, dz)   # noqa: E731
    pl.poly([(-w, zs[0]), (w, zs[0])] + stock.roof_profile(w, zs[3], zr, ARC), 'DbDark')
    R(-w, w, zs[0], zs[1], 'DbGrey')
    R(-w, w, zs[1], zs[1] + 0.05, 'DbWhite')
    for sx in (-1.0, 1.0):
        R(sx * 0.80 - 0.17, sx * 0.80 + 0.17, 1.17, 1.33, 'DbLamp', 0.01)
    R(-0.17, 0.17, 0.82, 1.01, 'DbWhite', 0.006)
    R(-0.14, 0.14, 0.85, 0.98, 'DbRed', 0.008)
    R(-0.45, 0.45, zs[0], 0.76, 'DbDark', -0.03)                    # the coupler's bay
    pl.build(mb)
    y0, y1 = e * (H_BODY + d - 0.3), e * (H_BODY + d + 0.28)        # Scharfenberg coupler
    rk.beam(mb, (0.0, y0, 0.64), (0.0, y1, 0.64), 0.22, 'DbUnder', caps=True)
    mb.box(-0.20, 0.20, min(y1, y1 - e * 0.14), max(y1, y1 - e * 0.14), 0.50, 0.78, 'DbWheel', bottom=True)


def body(mb):
    h = H_BODY
    for sg in (1.0, -1.0):
        pl, P, R = stock.side_plan(sg, HALF_W)
        R(-h, h, Z_BOT, Z_EAVES, 'DbRed')
        R(-h, h, Z_BOT, Z_SKIRT, 'DbGrey')
        R(-h, h, Z_SKIRT, Z_LINE, 'DbWhite')
        edges = [-h + 0.5] + [y + s * (DOOR_W / 2 + 0.35) for y in DOORS for s in (-1.0, 1.0)] + [h - 0.5]
        for a, b in zip(edges[0::2], edges[1::2]):                 # the window bands between the doors
            R(a, b, Z_WAIST, Z_WIN1, 'DbDark', -0.02)
            n = max(1, round((b - a) / 1.9))
            w = (b - a - 0.12) / n
            for i in range(n):
                R(a + 0.12 + i * w, a + (i + 1) * w, Z_WAIST + 0.07, Z_WIN1 - 0.07, 'DbGlass', -0.05)
        R(edges[0], edges[0] + 2.6, Z_WIN1 + 0.02, Z_WIN1 + 0.12, 'DbYellow')        # 1st class
        R(-1.5, 5.0, Z_WIN1 + 0.10, Z_EAVES - 0.06, 'DbRedDk', -0.02)                # louvres under the roof
        for yc in DOORS:
            R(yc - DOOR_W / 2, yc + DOOR_W / 2, Z_BOT + 0.06, 2.92, 'DbGrey', -0.05)
            R(yc - 0.015, yc + 0.015, Z_BOT + 0.06, 2.92, 'DbDark', -0.05)
            for s in (-1.0, 1.0):
                R(yc + s * 0.33 - 0.22, yc + s * 0.33 + 0.22, 1.40, 2.72, 'DbGlass', -0.08)
        for k in range(3):                                         # "REGIO DB" as bars
            R(-h + 1.0 + k * 0.62, -h + 1.5 + k * 0.62, 1.36, 1.56, 'DbWhite', 0.004)
        pl.build(mb)
    prof = stock.roof_profile(HALF_W, Z_EAVES, Z_ROOF, ARC)
    stock.roof(mb, -h, h, prof, 'DbRoof')
    for y0, y1, hw, top in ((-9.5, -6.5, 0.70, 0.14), (-5.2, -0.8, 0.85, 0.12), (0.4, 3.2, 0.60, 0.16), (5.0, 9.6, 0.85, 0.12)):
        mb.box(-hw, hw, y0, y1, Z_ROOF - 0.08, Z_ROOF + top, 'DbRib')
    for e in (1.0, -1.0):
        stock.bogie(mb, e * BOGIE_Y, AXLE, WHEEL_R, 0.70, 'DbUnder', 'DbWheel')
    mb.box(-1.25, 1.25, -5.5, 5.5, 0.30, Z_BOT, 'DbUnder', top=False, bottom=True)   # engines under the floor
    _face_to(mb, [(-HALF_W, -h, Z_BOT), (HALF_W, -h, Z_BOT), (HALF_W, h, Z_BOT), (-HALF_W, h, Z_BOT)], 'DbUnder', (0.0, 0.0, -60.0))


def main():
    mb = stock.MB(MATS)
    body(mb)
    nose(mb, 1.0)
    nose(mb, -1.0)
    ob = mb.finish('DB_641')
    st = stock.stats(ob)
    if not globals().get('BR641_NO_EXPORT'):
        st['glb'] = stock.export_glb(ob, OUT)
    ob.location = (float(globals().get('BR641_SHOW_X', -6.0)), 0.0, 0.0)
    return st


result = main()
