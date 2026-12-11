#!/usr/bin/env python3
"""Stylized low poly Zürich S-Bahn double-deck push-pull train (SBB DPZ).

Four vehicles, built from numbers in the manner of generate_wagon.py, after
photos of the refurbished trains: the locomotive Re 450 (one cab), the
double-deck coaches B (2nd class) and AB (1st / 2nd, yellow lines) and the
control car Bt (a cab at its far end). Blue body with a white band between
the doors, red doors over the bogies, red cab fronts, grey roof. Real sizes:
18.4 m locomotive, 26.8 m coaches, 2.78 m wide, 4.6 m high; one unit is
98.8 m long.

Frame as stock.py: length along Y, Z = 0 the rail top. The locomotive's cab
is at -Y (the GLB's +Z: the front in the simulator), the control car's cab
at +Y (the train's tail when the locomotive leads).

Run in the GUI (blender-mcp): set KIT_DIR (and DPZ_OUT), exec this file.
Run headless:  blender --background --python generate_dpz.py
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

OUT_DIR = (globals().get('DPZ_OUT')
           or os.path.normpath(os.path.join(KIT_DIR, '..', '..', 'provpilot', 'aircraft', 're450', 'model')))

# ---------------- dimensions ----------------
HALF_W = 1.39
COACH_L, COACH_PITCH = 26.4, 26.8      # body, and over the gangways
LOCO_L, LOCO_PITCH = 17.7, 18.4
Z_LOW, Z_SILL = 0.38, 1.00             # body bottom between the bogies / over them
X_LOW, X_RAMP = 7.3, 0.5               # the low part reaches this far from the middle
Z_EAVES, Z_ROOF = 3.85, 4.60
Z_W0, Z_W1 = 1.95, 2.75                # white band
DOOR_Y, DOOR_W = 9.5, 1.5              # doors over the bogies
BOGIE_Y, AXLE, WHEEL_R = 9.5, 1.25, 0.46
UP_N, UP_PITCH, UP_W, UP_Z0, UP_Z1 = 9, 1.72, 1.50, 2.97, 3.68      # upper deck windows
LO_N, LO_PITCH, LO_W, LO_Z0, LO_Z1 = 7, 1.72, 1.50, 0.98, 1.68      # lower deck windows
NOSE, NOSE_Z0, NOSE_Z1 = 0.30, 2.00, 3.60   # the cab front: this far out up to Z0, raked back to the body at Z1
APRON_Z = 0.62

LOCO_Z_EAVES, LOCO_Z_ROOF = 3.80, 4.28
LOCO_BOGIE_Y, LOCO_AXLE, LOCO_WHEEL_R = 5.6, 1.4, 0.55

MATS = {
    'DpzBlue':   ((0.012, 0.042, 0.250, 1), 0.45, 0.0),
    'DpzBlueDk': ((0.008, 0.025, 0.130, 1), 0.50, 0.0),
    'DpzWhite':  ((0.72, 0.73, 0.72, 1), 0.50, 0.0),
    'DpzRed':    ((0.50, 0.020, 0.014, 1), 0.45, 0.0),
    'DpzYellow': ((0.85, 0.62, 0.04, 1), 0.50, 0.0),
    'DpzDark':   ((0.030, 0.034, 0.040, 1), 0.60, 0.0),
    'DpzGlass':  ((0.025, 0.040, 0.050, 1), 0.10, 0.3),
    'DpzRoof':   ((0.30, 0.32, 0.33, 1), 0.75, 0.1),
    'DpzRib':    ((0.24, 0.26, 0.27, 1), 0.75, 0.1),
    'DpzUnder':  ((0.045, 0.045, 0.050, 1), 0.85, 0.0),
    'DpzWheel':  ((0.16, 0.16, 0.17, 1), 0.45, 0.8),
    'DpzMetal':  ((0.33, 0.34, 0.35, 1), 0.50, 0.7),
    'DpzLamp':   ((1.0, 0.93, 0.72, 1), 0.30, 0.0, 2.0),
    'DpzSign':   ((0.55, 0.80, 0.05, 1), 0.40, 0.0, 1.2),
    'DpzAmber':  ((1.0, 0.55, 0.05, 1), 0.40, 0.0, 1.2),
}


def side_plan(sg):
    """An upright plan for one side wall. Drawn in vehicle terms: R(y0, y1,
    z0, z1, material, depth) with y along the vehicle, so both sides carry a
    feature at the same place."""
    pl = Plan(xf=lambda x, y, z: (sg * (HALF_W + z), sg * x, y), skirt=0.0)

    def P(pts, mat, d=0.0):
        pl.poly([(sg * y, z) for y, z in pts], mat, d)

    def R(y0, y1, z0, z1, mat, d=0.0):
        P([(y0, z0), (y1, z0), (y1, z1), (y0, z1)], mat, d)
    return pl, P, R


def window_row(R, n, pitch, w, z0, z1):
    half = (n - 1) * pitch / 2 + w / 2 + 0.10
    R(-half, half, z0 - 0.07, z1 + 0.07, 'DpzDark', -0.02)        # one dark band, the panes in it
    for i in range(n):
        yc = (i - (n - 1) / 2) * pitch
        R(yc - w / 2, yc + w / 2, z0, z1, 'DpzGlass', -0.05)


def logo(R, y, z, letters='DpzDark', e=1.0):
    R(y, y + e * 0.46, z, z + 0.46, 'DpzRed', 0.004)
    for k in range(3):                                             # "SBB CFF FFS" as three bars
        R(y + e * (0.66 + k * 0.72), y + e * (1.22 + k * 0.72), z + 0.12, z + 0.34, letters, 0.004)


def cab_front(mb, e, h, z_eaves, prof):
    """The cab end at y = e * h: a red front, upright to NOSE_Z0, then the
    windscreen raked back to the body; lamps, the line display, buffers."""
    def out(z):
        return NOSE if z <= NOSE_Z0 else (NOSE * (NOSE_Z1 - z) / (NOSE_Z1 - NOSE_Z0) if z < NOSE_Z1 else 0.0)

    pl = Plan(xf=lambda x, y, z: (-e * x, e * (h + out(y) + z), y), skirt=0.0)
    R = lambda x0, x1, z0, z1, mat, d=0.0: pl.poly([(x0, z0), (x1, z0), (x1, z1), (x0, z1)], mat, d)   # noqa: E731
    W = HALF_W
    R(-W, W, APRON_Z, NOSE_Z0, 'DpzRed')
    R(-W, W, NOSE_Z0, NOSE_Z1, 'DpzRed')
    pl.poly([(-W, NOSE_Z1), (W, NOSE_Z1)] + list(prof), 'DpzRed')
    R(-W, W, APRON_Z, 0.98, 'DpzDark')                             # buffer beam
    R(-0.34, 0.34, 0.98, 1.30, 'DpzDark', 0.02)                    # coupler pocket
    for sx in (-1.0, 1.0):
        R(sx * 0.95 - 0.15, sx * 0.95 + 0.15, 1.42, 1.62, 'DpzLamp', 0.01)
        R(sx * 0.95 - 0.15, sx * 0.95 + 0.15, 1.64, 1.76, 'DpzDark', 0.01)
    R(-1.12, 1.12, NOSE_Z0 + 0.10, NOSE_Z1 - 0.12, 'DpzGlass', -0.03)
    R(-0.80, -0.42, NOSE_Z1 - 0.40, NOSE_Z1 - 0.20, 'DpzSign', -0.025)      # the line number
    R(-0.30, 0.55, NOSE_Z1 - 0.38, NOSE_Z1 - 0.22, 'DpzAmber', -0.025)      # the destination
    R(-0.14, 0.14, NOSE_Z1 + 0.06, NOSE_Z1 + 0.18, 'DpzLamp', 0.01)         # the third lamp
    pl.build(mb)
    for sx in (-1.0, 1.0):                                         # the nose's cheeks, underside and back
        _face_to(mb, [(sx * W, e * h, APRON_Z), (sx * W, e * (h + NOSE), APRON_Z), (sx * W, e * (h + NOSE), NOSE_Z0), (sx * W, e * h, NOSE_Z1)],
                 'DpzRed', (sx * 60.0, e * h, 2.0))
    _face_to(mb, [(-W, e * h, APRON_Z), (W, e * h, APRON_Z), (W, e * (h + NOSE), APRON_Z), (-W, e * (h + NOSE), APRON_Z)], 'DpzUnder', (0.0, e * h, -60.0))
    _face_to(mb, [(-W, e * h, APRON_Z), (W, e * h, APRON_Z), (W, e * h, Z_SILL), (-W, e * h, Z_SILL)], 'DpzUnder', (0.0, 0.0, 0.8))
    stock.buffers(mb, e, h + NOSE, 'DpzUnder', 'DpzWheel', reach=0.30)


def coach(name, cls, cab=0.0):
    """Double-deck coach. cls 'B' or 'AB'; cab = +1 for the control car."""
    mb = stock.MB(MATS)
    h = COACH_L / 2
    for sg in (1.0, -1.0):
        pl, P, R = side_plan(sg)
        xr = X_LOW + X_RAMP
        P([(-h, Z_SILL), (-xr, Z_SILL), (-X_LOW, Z_LOW), (X_LOW, Z_LOW), (xr, Z_SILL), (h, Z_SILL), (h, Z_EAVES), (-h, Z_EAVES)], 'DpzBlue')
        R(-X_LOW, X_LOW, Z_LOW, Z_LOW + 0.09, 'DpzDark')                       # sole bar
        d_in = DOOR_Y - DOOR_W / 2 - 0.12
        R(-d_in, d_in, Z_W0, Z_W1, 'DpzWhite')
        window_row(R, UP_N, UP_PITCH, UP_W, UP_Z0, UP_Z1)
        window_row(R, LO_N, LO_PITCH, LO_W, LO_Z0, LO_Z1)
        if cls == 'AB':                                            # 1st class: the yellow lines
            R(-d_in, d_in, Z_EAVES - 0.09, Z_EAVES, 'DpzYellow')
            R(-d_in, d_in, Z_W0 - 0.10, Z_W0 - 0.03, 'DpzYellow')
        for e in (1.0, -1.0):
            yc = e * DOOR_Y
            R(yc - DOOR_W / 2, yc + DOOR_W / 2, Z_SILL + 0.03, 3.22, 'DpzRed', -0.05)
            R(yc - 0.015, yc + 0.015, Z_SILL + 0.03, 3.22, 'DpzDark', -0.05)
            for s in (-1.0, 1.0):
                R(yc + s * 0.37 - 0.20, yc + s * 0.37 + 0.20, 1.92, 3.00, 'DpzGlass', -0.08)
            R(yc - DOOR_W / 2, yc + DOOR_W / 2, Z_SILL + 0.03, Z_SILL + 0.30, 'DpzWhite', -0.05)   # the kick plate
            if e == cab:
                R(e * (h - 2.55), e * h, Z_SILL, Z_EAVES, 'DpzRed')
                R(e * (h - 2.05), e * (h - 0.75), 2.22, 3.25, 'DpzDark', -0.02)
                R(e * (h - 1.98), e * (h - 0.82), 2.29, 3.18, 'DpzGlass', -0.05)
            else:                                                  # the end compartment's window
                R(e * (h - 2.55), e * (h - 1.05), 2.03, 2.87, 'DpzDark', -0.02)
                R(e * (h - 2.48), e * (h - 1.12), 2.10, 2.80, 'DpzGlass', -0.05)
        logo(R, -d_in + 0.35, Z_W0 + 0.17)
        pl.build(mb)
    prof = stock.roof_profile(HALF_W, Z_EAVES, Z_ROOF)
    stock.roof(mb, -h, h, prof, 'DpzRoof', 'DpzRib')
    for k in range(3):                                             # air conditioning on the roof
        yc = (k - 1) * 7.0
        mb.box(-0.62, 0.62, yc - 1.3, yc + 1.3, Z_ROOF - 0.10, Z_ROOF + 0.10, 'DpzRib')
    for e in (1.0, -1.0):
        if e == cab:
            cab_front(mb, e, h, Z_EAVES, prof)
        else:
            stock.end_wall(mb, e, h, HALF_W, Z_SILL, Z_EAVES, prof, 'DpzDark')
            stock.gangway(mb, e, h, 'DpzDark', 'DpzUnder', z0=1.15, z1=3.25, depth=(COACH_PITCH - COACH_L) / 2)
        stock.bogie(mb, e * BOGIE_Y, AXLE, WHEEL_R, Z_SILL, 'DpzUnder', 'DpzWheel')
    # the floor: over the bogies, the two ramps, the low part
    xr = X_LOW + X_RAMP
    dn = (0.0, 0.0, -60.0)
    for (ya, za), (yb, zb) in zip([(-h, Z_SILL), (-xr, Z_SILL), (-X_LOW, Z_LOW), (X_LOW, Z_LOW), (xr, Z_SILL)],
                                  [(-xr, Z_SILL), (-X_LOW, Z_LOW), (X_LOW, Z_LOW), (xr, Z_SILL), (h, Z_SILL)]):
        _face_to(mb, [(-HALF_W, ya, za), (HALF_W, ya, za), (HALF_W, yb, zb), (-HALF_W, yb, zb)], 'DpzUnder', dn)
    return mb.finish(name)


def loco(name):
    """Re 450: one cab (at -Y), the coaches' gangway at the other end."""
    mb = stock.MB(MATS)
    h = LOCO_L / 2
    cab = -1.0
    ze = LOCO_Z_EAVES
    for sg in (1.0, -1.0):
        pl, P, R = side_plan(sg)
        R(-h, h, Z_SILL, ze, 'DpzBlue')
        R(-h, h, Z_SILL, Z_SILL + 0.14, 'DpzDark')
        R(cab * (h - 2.6), cab * h, Z_SILL, ze, 'DpzRed')
        R(cab * (h - 2.05), cab * (h - 0.75), 2.22, 3.25, 'DpzDark', -0.02)
        R(cab * (h - 1.98), cab * (h - 0.82), 2.29, 3.18, 'DpzGlass', -0.05)
        R(cab * (h - 3.45), cab * (h - 2.75), Z_SILL + 0.14, 3.20, 'DpzBlueDk', -0.04)    # the driver's door
        R(cab * (h - 3.30), cab * (h - 2.90), 2.30, 3.05, 'DpzGlass', -0.07)
        y0, y1 = -h + 4.3, h - 0.9                                 # the machine room: louvres under the roof
        n = 7
        w = (y1 - y0) / n
        for i in range(n):
            R(y0 + i * w + 0.10, y0 + (i + 1) * w - 0.10, 2.75, ze - 0.22, 'DpzBlueDk', -0.04)
        logo(R, cab * (h - 4.6), 1.70, letters='DpzWhite', e=-cab)
        pl.build(mb)
    prof = stock.roof_profile(HALF_W, ze, LOCO_Z_ROOF)
    stock.roof(mb, -h, h, prof, 'DpzRoof', 'DpzRib')
    mb.box(-0.75, 0.75, -1.5, 2.4, LOCO_Z_ROOF - 0.08, LOCO_Z_ROOF + 0.22, 'DpzRib')       # roof equipment
    mb.box(-0.60, 0.60, -5.6, -3.0, LOCO_Z_ROOF - 0.08, LOCO_Z_ROOF + 0.14, 'DpzRib')
    stock.pantograph(mb, 6.6, 5.0, LOCO_Z_ROOF + 0.25, 'DpzMetal', 'DpzDark')
    cab_front(mb, cab, h, ze, prof)
    stock.end_wall(mb, -cab, h, HALF_W, Z_SILL, ze, prof, 'DpzDark')
    stock.gangway(mb, -cab, h, 'DpzDark', 'DpzUnder', z0=1.15, z1=3.25, depth=0.2)
    for e in (1.0, -1.0):
        stock.bogie(mb, e * LOCO_BOGIE_Y, LOCO_AXLE, LOCO_WHEEL_R, Z_SILL, 'DpzUnder', 'DpzWheel')
    mb.box(-1.20, 1.20, -3.0, 3.0, 0.36, Z_SILL, 'DpzUnder', top=False, bottom=True)        # transformer
    _face_to(mb, [(-HALF_W, -h, Z_SILL), (HALF_W, -h, Z_SILL), (HALF_W, h, Z_SILL), (-HALF_W, h, Z_SILL)], 'DpzUnder', (0.0, 0.0, -60.0))
    return mb.finish(name)


def main():
    made = [
        (loco('SBB_Re450'), 're450.glb'),
        (coach('SBB_DPZ_B', 'B'), 'dpz_b.glb'),
        (coach('SBB_DPZ_AB', 'AB'), 'dpz_ab.glb'),
        (coach('SBB_DPZ_Bt', 'B', cab=1.0), 'dpz_bt.glb'),
    ]
    out = []
    y = 0.0
    for i, (ob, fn) in enumerate(made):
        st = stock.stats(ob)
        if not globals().get('DPZ_NO_EXPORT'):
            st['glb'] = stock.export_glb(ob, os.path.join(OUT_DIR, fn))
        # shown as a train beside the origin: the locomotive first, towards -Y
        length = LOCO_PITCH if i == 0 else COACH_PITCH
        ob.location = (float(globals().get('DPZ_SHOW_X', 6.0)), y + length / 2, 0.0)
        y += length
        out.append(st)
    return {"vehicles": out}


result = main()
