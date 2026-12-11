"""OSM -> road kit: which road becomes which kit style, and who gives way.

This is the one place that reads OSM tags for looks. The kit
(scripts/road_kit/kit.py) knows styles: recipes for a cross-section. Here a
stretch of road (the tags of one OSM way) is mapped to a style, a lane
count, sidewalks and bridge; `junction_rules` decides stop lines, give-way
teeth and zebras from the node tags and the classes of the legs.
docs/ROAD_KIT.md has the table.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "road_kit"))
import kit                                                           # noqa: E402

VERGE_M = 1.5              # grass verge drawn beside a rural road (the kit element shows 2.5)
FEATURE_REACH_M = 35.0     # a signal / stop / give-way node this close to a junction belongs to it
MIN_TUBE_M = 60.0          # a tunnel this long is drawn as a tube with portals; shorter: open road
ZEBRA_REACH_M = 22.0       # a crossing node this close to a junction is drawn at the junction's mouth

# what a class is when nothing says it lies in a built-up area
RURAL = {"trunk": "main", "primary": "main", "secondary": "country", "tertiary": "minor",
         "primary_link": "main", "secondary_link": "country", "tertiary_link": "minor"}
# who yields to whom: lower = more important
PRIORITY = {"motorway": 0, "trunk": 1, "primary": 2, "secondary": 3, "tertiary": 4,
            "motorway_link": 0.5, "trunk_link": 1.5, "primary_link": 2.5, "secondary_link": 3.5, "tertiary_link": 4.5,
            "unclassified": 5, "residential": 6, "living_street": 7, "service": 8}

_SECS: list[dict] = []
_IDS: dict[tuple, int] = {}


def built_up(at) -> bool:
    """Kerbs and sidewalks instead of verges: a mapped sidewalk, street
    lighting or a speed limit of 50 or less."""
    if at.get("sidewalk") in ("both", "left", "right"):
        return True
    ms = at.get("maxspeed") or 0.0
    return bool(at.get("lit")) or 0.0 < ms <= 50.0


def style_of(at, oneway) -> str:
    cls = at["cls"]
    if cls == "motorway" or (cls == "trunk" and oneway):
        return "motorway" if oneway else "main"
    if cls in ("motorway_link", "trunk_link"):
        return "ramp"
    if cls in RURAL:
        return "urban" if built_up(at) else RURAL[cls]
    if cls == "unclassified":
        return "residential" if built_up(at) else "lane"
    if cls in ("residential", "living_street"):
        return "residential"
    return "service"


def sidewalks(at, style) -> tuple[bool, bool]:
    """(left, right) of the way's direction."""
    sw = at.get("sidewalk") or ""
    if sw == "both":
        return True, True
    if sw == "left":
        return True, False
    if sw == "right":
        return False, True
    if sw == "no" or at["cls"] == "living_street":
        return False, False
    return True, True                      # not mapped: a street has them


def section_id(at, oneway) -> int:
    """Index of the road_section of a span (see `section`)."""
    style = style_of(at, oneway)
    lanes = int(at.get("lanes") or 0)
    if style in ("residential", "lane", "service") and not oneway:
        lanes = 0                           # these are a width, not a lane count
    if style == "service":
        lanes, oneway_sec = 1, True         # one 3.5 m band whatever the direction
    else:
        oneway_sec = bool(oneway)
    sw = sidewalks(at, style) if kit.STYLES[style]["side"] == "kerb" else (False, False)
    tube = bool(at.get("tube"))
    key = (style, lanes, oneway_sec, sw, bool(at.get("bridge")), tube)
    k = _IDS.get(key)
    if k is None:
        rs = kit.road_section(style, lanes=lanes, oneway=oneway_sec, sidewalk=sw, bridge=bool(at.get("bridge")), verge=VERGE_M, tunnel=tube)
        rs["kerb"] = kit.STYLES[style]["side"] == "kerb" and not rs["bridge"] and not tube
        rs["out_w"] = (sum(w for w, _m, _z in rs["out_l"]), sum(w for w, _m, _z in rs["out_r"]))
        k = _IDS[key] = len(_SECS)
        _SECS.append(rs)
    return k


def section(k) -> dict:
    return _SECS[k]


def junction_rules(net, j):
    """Per leg (edge id, end): {'line': None | 'stop' | 'giveway',
    'zebra': bool}. A leg that only leaves the junction has no line.

      - a traffic signal node at or near the junction: every arriving leg
        stops at a stop line, kerbed legs get a zebra;
      - stop / give_way nodes say so themselves;
      - otherwise the two best-ranked legs are the through road and every
        leg of a lower class gives way; legs of equal class get nothing
        (priority to the right)."""
    legs = []
    for eid, end in j["legs"]:
        e = net.edges.get(eid)
        if e is None or getattr(e, "dead", False) or not hasattr(e, "sec"):
            continue
        at = e.spans[0][2] if end == 0 else e.spans[-1][2]
        near = set()
        zebra = False
        s0, s1 = float(e.s[0]), float(e.s[-1])
        for s, kind in getattr(e, "feat_s", ()):
            d = (s - s0) if end == 0 else (s1 - s)
            if kind == "crossing":
                zebra = zebra or d < ZEBRA_REACH_M
            elif d < FEATURE_REACH_M:
                near.add(kind)
        arrives = not e.oneway or end == 1
        legs.append({"key": (eid, end), "pri": PRIORITY[at["cls"]], "near": near, "zebra": zebra, "arrives": arrives,
                     "kerb": section(int(e.sec[0 if end == 0 else -1]))["kerb"], "len": s1 - s0})
    out = {}
    if len(legs) < 3:
        return {l["key"]: {"line": None, "zebra": l["zebra"]} for l in legs}
    signal = any("traffic_signals" in l["near"] for l in legs)
    ranks = sorted(l["pri"] for l in legs)
    through = ranks[1] if ranks[0] == ranks[1] else None        # two legs of the best class
    for l in legs:
        line = None
        if l["arrives"] and l["len"] > 9.0:
            if signal:
                line = "stop"
            elif "stop" in l["near"]:
                line = "stop"
            elif "give_way" in l["near"]:
                line = "giveway"
            elif through is not None and l["pri"] > through + 0.6:
                line = "giveway"
        out[l["key"]] = {"line": line, "zebra": l["zebra"] or (signal and l["kerb"] and l["len"] > 9.0)}
    return out
