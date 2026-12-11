"""OSM ways of a box in LV95, cached as JSON (the PBF scan takes a minute)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pyproj import Transformer

ROAD_CLASSES = ("motorway", "trunk", "primary", "secondary", "tertiary",
                "motorway_link", "trunk_link", "primary_link", "secondary_link", "tertiary_link")
MINOR_CLASSES = ("unclassified", "residential", "living_street")
SERVICE_CLASSES = ("service",)
NODE_FEATURES = ("crossing", "traffic_signals", "give_way", "stop")
_to_lv95 = Transformer.from_crs("EPSG:4326", "EPSG:2056", always_xy=True)
_to_wgs = Transformer.from_crs("EPSG:2056", "EPSG:4326", always_xy=True)


def _num(s, default=0.0):
    try:
        return float(str(s).split(";")[0].replace(",", ".").split()[0])
    except (ValueError, IndexError, AttributeError):
        return default


def _sidewalk(t):
    """'both' | 'left' | 'right' | 'no' | '' (not mapped)."""
    v = t.get("sidewalk")
    if v in ("both", "left", "right"):
        return v
    if v == "yes":
        return "both"
    if v in ("no", "none", "separate"):
        return "no"
    yes = lambda k: t.get(k) not in (None, "no", "none", "separate")       # noqa: E731
    if yes("sidewalk:both"):
        return "both"
    l, r = yes("sidewalk:left"), yes("sidewalk:right")
    if l or r:
        return "both" if l and r else ("left" if l else "right")
    return "no" if any(k in t for k in ("sidewalk:both", "sidewalk:left", "sidewalk:right")) else ""


def load(pbf: Path, bbox, cache_dir: Path | None = None, margin=300.0, classes=ROAD_CLASSES):
    """Road ways touching the LV95 box (plus margin): dicts with id, cls,
    pts [(E, N)], refs, oneway (travel direction = point order), lanes,
    width, bridge, tunnel, layer, roundabout, and what mapping.py reads:
    maxspeed, sidewalk, lit, surface, service, feat {point index: 'crossing'
    | 'traffic_signals' | 'give_way' | 'stop'} from the nodes' own tags."""
    e0, n0, e1, n1 = bbox
    classes = tuple(classes)
    key = hashlib.sha1(f"{pbf}:{pbf.stat().st_mtime_ns}:{bbox}:{margin}:{classes}:v3".encode()).hexdigest()[:16]
    cache = (cache_dir / f"osm_{key}.json") if cache_dir else None
    if cache and cache.exists():
        return json.load(open(cache))
    import osmium
    box = (e0 - margin, n0 - margin, e1 + margin, n1 + margin)
    lons, lats = zip(*[_to_wgs.transform(e, n) for e, n in ((box[0], box[1]), (box[2], box[1]), (box[0], box[3]), (box[2], box[3]))])
    wb = (min(lons), min(lats), max(lons), max(lats))
    ways = []
    feats = {}

    class H(osmium.SimpleHandler):
        def node(self, n):
            k = n.tags.get("highway")
            if k in NODE_FEATURES and n.location.valid() and wb[0] <= n.location.lon <= wb[2] and wb[1] <= n.location.lat <= wb[3]:
                if k == "crossing" and (n.tags.get("crossing") in ("no", "unmarked") or n.tags.get("crossing:markings") == "no"):
                    return
                feats[n.id] = k

        def way(self, w):
            t = w.tags
            cls = t.get("highway")
            if cls not in classes or t.get("area") == "yes" or t.get("access") in ("no", "private") and cls == "service":
                return
            try:
                nodes = [(nd.ref, nd.lon, nd.lat) for nd in w.nodes if nd.location.valid()]
            except osmium.InvalidLocationError:
                return
            if len(nodes) < 2 or not any(wb[0] <= lo <= wb[2] and wb[1] <= la <= wb[3] for _r, lo, la in nodes):
                return
            ring = t.get("junction") in ("roundabout", "circular")
            ow = t.get("oneway")
            oneway = ow in ("yes", "1", "true", "-1") or (ow is None and (cls == "motorway" or ring))
            if ow == "-1":
                nodes.reverse()
            tunnel = t.get("tunnel") in ("yes", "true", "1", "building_passage", "covered") or t.get("covered") == "yes"
            ways.append({
                "id": w.id, "cls": cls, "refs": [r for r, _lo, _la in nodes],
                "pts": [list(_to_lv95.transform(lo, la)) for _r, lo, la in nodes],
                "oneway": bool(oneway), "lanes": int(_num(t.get("lanes"), 0)), "width": _num(t.get("width"), 0.0),
                "bridge": t.get("bridge") not in (None, "no") and not tunnel, "tunnel": bool(tunnel),
                "layer": int(_num(t.get("layer"), 0)), "roundabout": ring, "name": t.get("name", ""),
                "maxspeed": _num(t.get("maxspeed"), 0.0), "sidewalk": _sidewalk(t),
                "lit": t.get("lit") == "yes", "surface": t.get("surface", ""), "service": t.get("service", ""),
                "feat": {str(i): feats[r] for i, (r, _lo, _la) in enumerate(nodes) if r in feats},
            })

    H().apply_file(str(pbf), locations=True, idx="flex_mem")
    if cache:
        cache.parent.mkdir(parents=True, exist_ok=True)
        json.dump(ways, open(cache, "w"))
    return ways
