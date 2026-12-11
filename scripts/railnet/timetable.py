"""The timetable of the baked railway: every scheduled train of a GTFS feed
that calls at two neighbouring stops on the baked tracks, routed over the
track graph of the rail bake.

  rails/timetable.json   services (the days each runs), paths (the way between
                         two stops as track states) and runs (a train: its legs
                         with departure, arrival and path)

Read by RailTraffic (src/rail_traffic.cpp), which moves the trains by the
clock. The feed is the Swiss one of opentransportdata.swiss ("Fahrplan
(GTFS2020)", free, no key), about 300 MB zipped:

  cd scripts && ../.venv/bin/python3 -m railnet.timetable \
      --rails-dir <region>/rails --gtfs /path/gtfs_fp2026_xxxx.zip

A stop belongs to the bake when a baked track passes its platform. GTFS gives
every platform its own position, so the train takes the track at that
platform. A leg is kept when the way over the baked tracks fits the time the
timetable gives it; a train that leaves the bake disappears at its last stop
on it and one that comes from outside appears at its first.
"""
from __future__ import annotations

import argparse
import csv
import datetime
import heapq
import io
import json
import math
import pickle
import zipfile
from collections import defaultdict
from pathlib import Path

import numpy as np

RAIL_TYPES = set(range(100, 118)) | {2}
PLATFORM_REACH = 15.0     # a platform's position to its track
STATION_REACH = 80.0      # a stop without platforms to its tracks
STATION_AROUND = 150.0    # the last resort: any track this near to a platform of the station
END_ROOM = 105.0          # the middle of a train stays this far from a dead end
MARGIN = 130.0            # track kept before and after a leg's stops (the train's length)
MAX_SPEED = 45.0          # m/s: a leg that needs more does not run over the baked tracks


class Graph:
    def __init__(self, rails_dir):
        doc = json.load(open(Path(rails_dir) / "tracks.json"))
        self.p, self.cum, self.length = {}, {}, {}
        for k, v in doc["tracks"].items():
            p = np.array(v["pts"], dtype=float)[:, :2]
            if len(p) < 2:
                continue
            self.p[int(k)] = p
            self.cum[int(k)] = np.concatenate(([0.0], np.cumsum(np.hypot(*np.diff(p, axis=0).T))))
            self.length[int(k)] = float(self.cum[int(k)][-1])
        key = lambda s: (int(s.split(":")[0]), int(s.split(":")[1]))
        self.succ = {key(k): [tuple(x) for x in v if x[0] in self.p] for k, v in doc["succ"].items()}
        self.straight = {key(k): tuple(v) for k, v in doc["straight"].items()}
        self.cost = {(int(k), d): v[d] for k, v in doc["cost"].items() for d in (0, 1)}
        from scipy.spatial import cKDTree
        ids = list(self.p)
        self.own = np.concatenate([np.full(len(self.p[t]), t) for t in ids])
        self.tree = cKDTree(np.vstack([self.p[t] for t in ids]))
        self._from = {}

    def project(self, t, xy):
        """(distance, metres along) of the point on track t nearest to xy."""
        p, cum = self.p[t], self.cum[t]
        a, b = p[:-1], p[1:]
        ab = b - a
        f = np.clip(((xy - a) * ab).sum(1) / np.maximum(1e-9, (ab * ab).sum(1)), 0.0, 1.0)
        d = np.hypot(*(a + ab * f[:, None] - xy).T)
        k = int(np.argmin(d))
        return float(d[k]), float(cum[k] + f[k] * (cum[k + 1] - cum[k]))

    def clamp(self, t, s):
        """Keep a stop's point END_ROOM from a dead end: the train is centred on it."""
        L = self.length[t]
        room = min(END_ROOM, L / 2.0)
        if not self.succ.get((t, 0)):
            s = min(s, L - room)
        if not self.succ.get((t, 1)):
            s = max(s, room)
        return s

    def near(self, xy, reach):
        """[(distance, track, metres along)] of the tracks within reach, nearest first."""
        out = []
        for t in {int(self.own[i]) for i in self.tree.query_ball_point(xy, reach + 6.0)}:
            d, s = self.project(t, xy)
            if d <= reach:
                out.append((d, t, round(self.clamp(t, s), 1)))
        return sorted(out)

    def _dijkstra(self, t0, s0):
        """Cost to the entry of every state from the point s0 on track t0, and the way there."""
        key = (t0, s0)
        if key in self._from:
            return self._from[key]
        L = self.length[t0]
        dist, prev = {(t0, 0): 0.0, (t0, 1): 0.0}, {}
        heap = [(0.0, t0, 0), (0.0, t0, 1)]
        while heap:
            c, t, d = heapq.heappop(heap)
            if c > dist.get((t, d), 1e18):
                continue
            if t == t0 and c == 0.0:
                step = self.cost[(t, d)] * ((L - s0) if d == 0 else s0) / max(L, 1e-6)
            else:
                step = self.cost[(t, d)]
            for nt, nd in self.succ.get((t, d), ()):
                if nt == t0:
                    continue          # no loop back through the start
                if c + step < dist.get((nt, nd), 1e18):
                    dist[(nt, nd)], prev[(nt, nd)] = c + step, (t, d)
                    heapq.heappush(heap, (c + step, nt, nd))
        self._from[key] = (dist, prev)
        return dist, prev

    def route(self, t0, s0, targets):
        """Cheapest way from (t0, s0) to one of targets [(track, s)]:
        (cost, states, end track, end s, metres) or None."""
        dist, prev = self._dijkstra(t0, s0)
        best = None
        for t1, s1 in targets:
            L = self.length[t1]
            if t1 == t0:
                if abs(s1 - s0) < 1.0:
                    continue
                d = 0 if s1 > s0 else 1
                c = self.cost[(t1, d)] * abs(s1 - s0) / max(L, 1e-6)
                if best is None or c < best[0]:
                    best = (c, [(t1, d)], t1, s1, abs(s1 - s0))
                continue
            for d in (0, 1):
                if (t1, d) not in prev:
                    continue
                part = s1 if d == 0 else L - s1
                c = dist[(t1, d)] + self.cost[(t1, d)] * part / max(L, 1e-6)
                if best is None or c < best[0]:
                    best = (c, (t1, d), t1, s1, part)
        if best is None or isinstance(best[1], list):
            return best
        states, cur = [], best[1]
        while cur in prev:
            states.append(cur)
            cur = prev[cur]
        states.append(cur)
        states.reverse()
        first = states[0]
        metres = best[4] + ((self.length[t0] - s0) if first[1] == 0 else s0) + sum(self.length[t] for t, _d in states[1:-1])
        return (best[0], states, best[2], best[3], metres)

    def with_margins(self, states, s0, s1):
        """The leg's states with track before and after for the train's length:
        (states, metres from the first state's start to the first stop)."""
        t, d = states[0]
        before = s0 if d == 0 else self.length[t] - s0
        head, cur = [], (t, 1 - d)
        while before < MARGIN and cur in self.straight and len(head) < 20:
            cur = self.straight[cur]
            head.append((cur[0], 1 - cur[1]))
            before += self.length[cur[0]]
        t, d = states[-1]
        after = (self.length[t] - s1) if d == 0 else s1
        tail, cur = [], (t, d)
        while after < MARGIN and cur in self.straight and len(tail) < 20:
            cur = self.straight[cur]
            tail.append(cur)
            after += self.length[cur[0]]
        return head[::-1] + list(states) + tail, before


def _rows(z, name):
    with z.open(name) as f:
        yield from csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig", newline=""))


def _secs(t):
    h, m, s = t.split(":")
    return int(h) * 3600 + int(m) * 60 + int(s)


def read_feed(gtfs, g, cache):
    """The feed's rows that concern the bake: stops on the tracks, the rail
    trips that call at two of them, their services. Cached beside the feed."""
    key = (Path(gtfs).stat().st_size, len(g.p), round(sum(g.length.values())), "v2")
    if cache.exists():
        data = pickle.load(open(cache, "rb"))
        if data.get("key") == key:
            return data
    import pyproj
    to_lv95 = pyproj.Transformer.from_crs(4326, 2056, always_xy=True)
    z = zipfile.ZipFile(gtfs)
    stops = {}
    for r in _rows(z, "stops.txt"):
        try:
            lat, lon = float(r["stop_lat"]), float(r["stop_lon"])
        except ValueError:
            continue
        if not (45.0 < lat < 48.5 and 5.5 < lon < 11.0):
            continue
        e, n = to_lv95.transform(lon, lat)
        plat = r.get("platform_code", "") != ""
        if g.near(np.array([e, n]), PLATFORM_REACH if plat else STATION_REACH):
            stops[r["stop_id"]] = {"name": r["stop_name"], "e": e, "n": n, "platform": plat}
    print(f"  {len(stops)} stops on the baked tracks")
    agencies = {r["agency_id"]: r["agency_name"] for r in _rows(z, "agency.txt")}
    rail_routes = {}
    for r in _rows(z, "routes.txt"):
        if int(r["route_type"] or 0) in RAIL_TYPES:
            rail_routes[r["route_id"]] = (r["route_short_name"], int(r["route_type"]), agencies.get(r.get("agency_id", ""), ""))
    calls = defaultdict(list)
    with z.open("stop_times.txt") as f:
        head = f.readline().decode("utf-8-sig").strip().replace('"', "").split(",")
        ci = [head.index(k) for k in ("trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence")]
        for raw in f:
            c = raw.decode("utf-8").rstrip("\r\n").split(",")
            sid = c[ci[3]].strip('"')
            if sid in stops:
                calls[c[ci[0]].strip('"')].append((int(c[ci[4]].strip('"')), _secs(c[ci[1]].strip('"')), _secs(c[ci[2]].strip('"')), sid))
    calls = {k: sorted(v) for k, v in calls.items() if len(v) >= 2}
    trips = {}
    for r in _rows(z, "trips.txt"):
        if r["trip_id"] in calls and r["route_id"] in rail_routes:
            nm, kind, op = rail_routes[r["route_id"]]
            trips[r["trip_id"]] = {"service": r["service_id"], "name": nm, "kind": kind, "op": op, "number": r.get("trip_short_name", ""),
                                   "to": r.get("trip_headsign", ""), "calls": calls[r["trip_id"]]}
    print(f"  {len(trips)} rail trips with two or more stops on them")
    used = {t["service"] for t in trips.values()}
    info = next(_rows(z, "feed_info.txt"))
    day0 = datetime.date(int(info["feed_start_date"][:4]), int(info["feed_start_date"][4:6]), int(info["feed_start_date"][6:]))
    day1 = datetime.date(int(info["feed_end_date"][:4]), int(info["feed_end_date"][4:6]), int(info["feed_end_date"][6:]))
    days = (day1 - day0).days + 1
    idx = lambda s: (datetime.date(int(s[:4]), int(s[4:6]), int(s[6:])) - day0).days
    service = {}
    wd = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    for r in _rows(z, "calendar.txt"):
        if r["service_id"] not in used:
            continue
        bits = np.zeros(days, dtype=bool)
        a, b = max(0, idx(r["start_date"])), min(days - 1, idx(r["end_date"]))
        for i in range(a, b + 1):
            bits[i] = r[wd[(day0 + datetime.timedelta(days=i)).weekday()]] == "1"
        service[r["service_id"]] = bits
    with z.open("calendar_dates.txt") as f:
        f.readline()
        for raw in f:
            c = raw.decode("utf-8").rstrip("\r\n").replace('"', "").split(",")
            if c[0] in used:
                i = idx(c[1])
                if 0 <= i < days:
                    service.setdefault(c[0], np.zeros(days, dtype=bool))[i] = c[2] == "1"
    data = {"key": key, "stops": stops, "trips": trips, "service": service, "day0": day0.isoformat(), "days": days,
            "version": info.get("feed_version", "")}
    pickle.dump(data, open(cache, "wb"))
    return data


def build(rails_dir, gtfs, cache=None):
    g = Graph(rails_dir)
    data = read_feed(gtfs, g, Path(cache) if cache else Path(gtfs).with_suffix(".railnet.pkl"))
    stops = data["stops"]
    cand, wide = {}, {}

    def candidates(sid):
        """The tracks a train can stand on at this stop: [(track, s)]."""
        if sid not in cand:
            s = stops[sid]
            near = g.near(np.array([s["e"], s["n"]]), PLATFORM_REACH if s["platform"] else STATION_REACH)
            slack = 3.5 if s["platform"] else STATION_REACH
            cand[sid] = [(t, at) for d, t, at in near if d <= near[0][0] + slack]
            wide[sid] = [(t, at) for d, t, at in near]
        return cand[sid]

    siblings = defaultdict(list)          # the stops (platforms) of a station, by its name
    for sid, st in stops.items():
        siblings[st["name"]].append(sid)

    far = {}

    def around(sid):
        """Every track within STATION_AROUND of a platform of the stop's station: [(track, s)]."""
        name = stops[sid]["name"]
        if name not in far:
            far[name] = sorted({(t, at) for x in siblings[name]
                                for _d, t, at in g.near(np.array([stops[x]["e"], stops[x]["n"]]), STATION_AROUND)})
        return far[name]

    def way(a, b, here, loose):
        """The cheapest way from stop a (from the track the train stands on, if any) to stop b.
        loose 1: any track within reach of the two stops, not only the nearest (a stop point sits
        on the platform, and at an island platform the nearest track can be the wrong one);
        loose 2: any track of the two stations (the feed's platform is not on the baked way)."""
        candidates(a), candidates(b)
        ca, cb = (wide[a], wide[b]) if loose else (cand[a], cand[b])
        if loose == 2:        # any track of the two stations (a bay platform lies well off the others)
            ca, cb = around(a), around(b)
        best = None
        for t0, s0 in ([here] if here is not None and not loose else ca):
            r = g.route(t0, s0, cb)
            if r is not None and (best is None or r[0] < best[1][0]):
                best = ((t0, s0), r)
        if best is None and here is not None and not loose:      # not from the track it arrived on: from any at the platform
            for t0, s0 in ca:
                r = g.route(t0, s0, cb)
                if r is not None and (best is None or r[0] < best[1][0]):
                    best = ((t0, s0), r)
        return best

    paths, path_ix, services, service_ix = [], {}, [], {}
    operator_ix = {}          # the railway company of a run (GTFS agency): the simulator picks the train by it
    runs, dropped, legs_n, pairs = [], defaultdict(int), 0, defaultdict(int)
    # A line whose timetable stops before the feed's last day, with nothing else calling at its
    # stops from then on (a foreign one, delivered for a part of the year), keeps running: its fullest
    # week repeats to the end. A line that ends because another took its place stays ended.
    line = lambda trip: (trip.get("op", ""), trip["name"])
    hops = lambda trip: {(stops[a[3]]["name"], stops[b[3]]["name"]) for a, b in zip(trip["calls"], trip["calls"][1:])}
    days = data["days"]
    op_last, late = defaultdict(int), set()
    for trip in data["trips"].values():
        bits = data["service"].get(trip["service"])
        if bits is not None and bits.any():
            op_last[line(trip)] = max(op_last[line(trip)], int(np.flatnonzero(bits)[-1]))
            if bits[-7:].any():
                late |= hops(trip)
    ended = {k: set() for k, last in op_last.items() if 7 <= last < days - 7}
    for trip in data["trips"].values():
        if line(trip) in ended:
            ended[line(trip)] |= hops(trip)
    carry = {k for k, h in ended.items() if h and len(h & late) * 2 < len(h)}
    carried = {}
    count = {k: np.zeros(days, dtype=int) for k in carry}      # the line's legs (stop to stop) day by day
    for trip in data["trips"].values():
        bits = data["service"].get(trip["service"])
        if bits is not None and line(trip) in carry:
            count[line(trip)] += bits * (len(trip["calls"]) - 1)
    week = {}             # the first day of the line's fullest week: that one repeats
    for k, c in count.items():
        sums = np.convolve(c, np.ones(7, dtype=int), "valid")[: max(1, op_last[k] - 5)]
        week[k] = int(np.argmax(sums))

    def service_bits(trip):
        bits = data["service"].get(trip["service"])
        if bits is None or line(trip) not in carry:
            return bits
        last, w = op_last[line(trip)], week[line(trip)]
        k = (trip["service"], last, w)
        if k not in carried:
            b = bits.copy()
            for i in range(last + 1, len(b)):
                b[i] = bits[w + (i - w) % 7]
            carried[k] = b
        return carried[k]

    for op in sorted(carry):
        print(f"  {op[0]} {op[1]}: its timetable ends on day {op_last[op]} of {days} and nothing takes its place, its fullest week (from day {week[op]}) repeats from there")
    for trip in data["trips"].values():
        bits = service_bits(trip)
        if bits is None or not bits.any():
            continue
        calls = trip["calls"]
        here, legs, start = None, [], None        # here: (track, s) where the train stands

        def close():
            nonlocal legs, here, start
            if legs:
                key = np.packbits(bits).tobytes().hex()
                if key not in service_ix:
                    service_ix[key] = len(services)
                    services.append(key)
                op = trip.get("op", "")
                if op not in operator_ix:
                    operator_ix[op] = len(operator_ix)
                runs.append({"s": service_ix[key], "n": trip["name"], "k": trip["kind"], "o": operator_ix[op], "to": trip["to"],
                             "t0": start, "t1": max(legs[-1][1] + 60, last_dep), "l": legs})
            legs, here, start = [], None, None

        last_dep = 0
        for (q0, arr0, dep0, a), (q1, arr1, dep1, b) in zip(calls, calls[1:]):
            if q1 != q0 + 1:
                dropped["leaves the bake between the stops"] += 1
                close()
                continue
            dur = max(30, arr1 - dep0)
            fits = lambda w: w is not None and w[1][4] / (dur + 60.0) <= MAX_SPEED
            best = way(a, b, here, False)
            for level in (1, 2):
                if not fits(best):
                    loose = way(a, b, here, level)
                    if loose is not None and (fits(loose) or best is None):
                        best = loose
            if best is None:
                dropped["no way over the baked tracks"] += 1
                pairs[(stops[a]["name"], stops[b]["name"])] += 1
                close()
                continue
            (t0, s0), (_c, states, t1, s1, metres) = best
            if not fits(best):
                dropped["too far for the time (the real way is not baked)"] += 1
                pairs[(stops[a]["name"], stops[b]["name"])] += 1
                close()
                continue
            if here is not None and (t0, s0) != here:
                close()
            pk = (t0, s0, t1, s1, tuple(states))
            if pk not in path_ix:
                st, a_m = g.with_margins(states, s0, s1)
                path_ix[pk] = len(paths)
                paths.append({"st": [list(x) for x in st], "a": round(a_m, 1), "b": round(a_m + metres, 1)})
            if not legs:
                start = min(arr0, dep0)
            legs.append([dep0, max(arr1, dep0 + 30), path_ix[pk]])
            legs_n += 1
            here, last_dep = (t1, s1), max(dep1, arr1)
        close()
    runs.sort(key=lambda r: r["t0"])
    out = {"schema_version": 1, "feed": data["version"], "day0": data["day0"], "days": data["days"],
           "services": services, "operators": list(operator_ix), "paths": paths, "runs": runs}
    json.dump(out, open(Path(rails_dir) / "timetable.json", "w"), ensure_ascii=False, separators=(",", ":"))
    print(f"  {len(runs)} runs, {legs_n} legs over {len(paths)} paths, {len(services)} services")
    for why, n in sorted(dropped.items()):
        print(f"  {n} legs left out: {why}")
    for (a, b), n in sorted(pairs.items(), key=lambda kv: -kv[1])[:14]:
        print(f"    {n:6d}  {a} - {b}")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rails-dir", required=True)
    ap.add_argument("--gtfs", required=True)
    ap.add_argument("--cache")
    a = ap.parse_args()
    build(a.rails_dir, a.gtfs, a.cache)


if __name__ == "__main__":
    main()
