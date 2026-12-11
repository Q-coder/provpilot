"""OSM railway data of a box in LV95, cached as JSON (a PBF scan takes minutes).

  tracks     railway=rail ways: every track is its own way in OSM
  nodes      what the track nodes say: switch, crossing, buffer stop,
             level crossing, signal
  platforms  railway=platform / public_transport=platform (areas and lines)
  buildings  building=train_station and roofs (the platform canopies)
  stations   railway=station / halt nodes (name)
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pyproj import Transformer

_to_lv95 = Transformer.from_crs("EPSG:4326", "EPSG:2056", always_xy=True)
_to_wgs = Transformer.from_crs("EPSG:2056", "EPSG:4326", always_xy=True)
TRACK_CLASSES = ("rail",)
NODE_KINDS = ("switch", "railway_crossing", "buffer_stop", "level_crossing", "crossing", "signal")
STATION_BUILDINGS = ("train_station", "roof", "transportation")


def _num(s, default=0.0):
    try:
        return float(str(s).split(";")[0].replace(",", ".").split()[0])
    except (ValueError, IndexError, AttributeError):
        return default


def _wgs_box(bbox, margin):
    e0, n0, e1, n1 = bbox
    box = (e0 - margin, n0 - margin, e1 + margin, n1 + margin)
    lons, lats = zip(*[_to_wgs.transform(e, n) for e, n in ((box[0], box[1]), (box[2], box[1]), (box[0], box[3]), (box[2], box[3]))])
    return min(lons), min(lats), max(lons), max(lats)


def load(pbfs, bbox, cache_dir: Path | None = None, margin=300.0):
    """{'tracks': [...], 'nodes': {ref: {...}}, 'platforms': [...],
    'buildings': [...], 'stations': [...]} of the LV95 box, from one or more
    PBF files (a line that leaves the country: the same way id counts once)."""
    pbfs = [Path(p) for p in pbfs]
    key = hashlib.sha1((":".join(f"{p}:{p.stat().st_mtime_ns}" for p in pbfs) + f":{bbox}:{margin}:v9").encode()).hexdigest()[:16]
    cache = (cache_dir / f"rail_{key}.json") if cache_dir else None
    if cache and cache.exists():
        return json.load(open(cache))
    import osmium
    wb = _wgs_box(bbox, margin)
    out = {"tracks": [], "nodes": {}, "platforms": [], "buildings": [], "stations": []}
    seen_ways, seen_nodes = set(), set()

    def inside(lon, lat):
        return wb[0] <= lon <= wb[2] and wb[1] <= lat <= wb[3]

    def lv(lon, lat):
        e, n = _to_lv95.transform(lon, lat)
        return [round(e, 3), round(n, 3)]

    class H(osmium.SimpleHandler):
        src = 0

        def node(self, n):
            t = n.tags
            k = t.get("railway")
            if k is None or not n.location.valid() or not inside(n.location.lon, n.location.lat) or n.id in seen_nodes:
                return
            if k in NODE_KINDS:
                seen_nodes.add(n.id)
                out["nodes"][str(n.id)] = {
                    "kind": k, "pos": lv(n.location.lon, n.location.lat),
                    "switch": t.get("railway:switch", ""), "ref": t.get("ref", ""),
                    "signal": t.get("railway:signal:main", "") or t.get("railway:signal:combined", "")
                    or ("distant" if t.get("railway:signal:distant") else "") or ("minor" if t.get("railway:signal:minor") or t.get("railway:signal:shunting") else ""),
                    "dir": t.get("railway:signal:direction", ""), "side": t.get("railway:signal:position", ""),
                    "barrier": t.get("crossing:barrier", ""),
                }
            elif k in ("station", "halt") and t.get("station") not in ("subway", "light_rail", "funicular"):
                seen_nodes.add(n.id)
                out["stations"].append({"id": n.id, "kind": k, "name": t.get("name", ""), "pos": lv(n.location.lon, n.location.lat)})

        def way(self, w):
            t = w.tags
            rw, bld = t.get("railway"), t.get("building")
            # any public transport platform: those not beside a track are dropped later (emit.Extras)
            plat = rw == "platform" or (t.get("public_transport") == "platform" and t.get("bus") != "yes" and t.get("tram") != "yes")
            # a line closed for renewal is mapped as railway=construction + construction=rail
            # (the Hochrhein line during its electrification): its track is there
            track = rw in TRACK_CLASSES or (rw == "construction" and (
                t.get("construction") in TRACK_CLASSES or t.get("construction:railway") in TRACK_CLASSES or t.get("usage") in ("main", "branch")))
            station = bld in STATION_BUILDINGS or (bld is not None and (rw == "station" or t.get("public_transport") == "station"))
            if not (plat or track or station) or w.id in seen_ways:
                return
            try:
                nodes = [(nd.ref, nd.lon, nd.lat) for nd in w.nodes if nd.location.valid()]
            except osmium.InvalidLocationError:
                return
            if len(nodes) < 2 or not any(inside(lo, la) for _r, lo, la in nodes):
                return
            seen_ways.add(w.id)
            pts = [lv(lo, la) for _r, lo, la in nodes]
            layer = int(_num(t.get("layer"), 0))
            if track:
                tunnel = t.get("tunnel") in ("yes", "true", "1")     # not a covered track (a station hall, a building passage)
                out["tracks"].append({
                    "id": w.id, "refs": [r for r, _lo, _la in nodes], "pts": pts, "src": self.src,
                    "usage": t.get("usage", ""), "service": t.get("service", ""),
                    "electrified": t.get("electrified", "") not in ("", "no"),
                    "bridge": t.get("bridge") not in (None, "no") and not tunnel, "viaduct": t.get("bridge") == "viaduct",
                    "structure": t.get("bridge:structure", ""), "tunnel": bool(tunnel), "layer": layer,
                    "covered": t.get("covered") == "yes" or t.get("tunnel") in ("covered", "building_passage"),
                    "cutting": t.get("cutting") not in (None, "no"), "maxspeed": _num(t.get("maxspeed"), 0.0),
                    "name": t.get("name", ""), "track_ref": t.get("railway:track_ref", ""),
                    "passenger": t.get("passenger_lines", ""), "gauge": _num(t.get("gauge"), 1435.0),
                })
            elif plat:
                closed = nodes[0][0] == nodes[-1][0] and len(nodes) >= 4
                out["platforms"].append({
                    "id": w.id, "pts": pts, "area": bool(closed and t.get("area") != "no"), "ref": t.get("ref", ""),
                    "layer": layer, "level": _num(t.get("level"), 0.0), "tunnel": t.get("tunnel") == "yes" or t.get("location") == "underground" or t.get("indoor") == "yes",
                    "covered": t.get("covered") == "yes" or t.get("shelter") == "yes", "height": _num(t.get("height"), 0.0),
                })
            elif nodes[0][0] == nodes[-1][0] and len(nodes) >= 4:
                out["buildings"].append({
                    "id": w.id, "pts": pts, "kind": "roof" if bld == "roof" else "station", "layer": layer,
                    "height": _num(t.get("height"), 0.0), "levels": _num(t.get("building:levels"), 0.0),
                    "min_height": _num(t.get("min_height"), 0.0), "name": t.get("name", ""),
                })

    filt = osmium.filter.KeyFilter("railway", "public_transport", "building")
    for i, pbf in enumerate(pbfs):
        h = H()
        h.src = i                   # the file a track comes from (the first one that has it)
        h.apply_file(str(pbf), locations=True, idx="flex_mem", filters=[filt])
    if cache:
        cache.parent.mkdir(parents=True, exist_ok=True)
        json.dump(out, open(cache, "w"))
    return out
