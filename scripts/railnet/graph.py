"""The track graph a train rides on, and the stations it can start from.

  rails/tracks.json    tracks (polylines E, N, sleeper top), and for every
                       (track, direction of travel) the track that follows:
                       "next" with the switches set towards the goal station,
                       "straight" with every switch set straight on
  rails/stations.json  stations with their platform tracks: where a train
                       stands and which way it looks (towards the goal)

Read by DriveMode (src/drive_mode.cpp) and the welcome screen.
"""
from __future__ import annotations

import heapq
import json
import math
from collections import defaultdict

import numpy as np
import shapely

from . import net as rnet

MAX_DEV_DEG = 30.0        # a train does not turn sharper than this at a node
WRONG_SIDE = 1.6          # cost factor of running on the right-hand track of a double line (Swiss trains keep left)


def state_costs(net):
    """{(track, dir): cost}: the track's length, more on sidings and yard
    tracks, and more on the wrong track of a double line: the other running
    track lies on the LEFT of the direction of travel."""
    from scipy.spatial import cKDTree
    run = [t for t in net.tracks.values() if t.attrs["service"] == ""]
    P = np.vstack([t.p for t in run])
    own = np.concatenate([np.full(len(t.p), t.id) for t in run])
    tube = np.concatenate([np.full(len(t.p), t.mode == rnet.TUBE) for t in run])
    tree = cKDTree(P)
    out = {}
    for t in net.tracks.values():
        base = t.length * rnet.SERVICE_COST.get(t.attrs["service"], 3.0)
        left = right = n = 0
        if t.attrs["service"] == "":
            for k in range(0, len(t.p), 4):
                n += 1
                l = r = False
                for i in tree.query_ball_point(t.p[k], 5.6):
                    if own[i] == t.id or tube[i] != (t.mode == rnet.TUBE):
                        continue
                    off = float(np.dot(P[i] - t.p[k], t.nl[k]))
                    if abs(off) < 2.5:
                        continue
                    l, r = l or off > 0, r or off < 0
                left += l and not r
                right += r and not l
        for d in (0, 1):
            wrong = (left if d == 0 else right) > 0.6 * max(1, n)       # backwards, left and right swap
            out[(t.id, d)] = base * (WRONG_SIDE if wrong else 1.0)
    return out


def _successors(net):
    """{(track, dir): [(deviation deg, track, dir)]}; dir 0 = from a to b."""
    succ = defaultdict(list)
    for ref, legs in net.nodes.items():
        dirs = {}
        for tid, end in legs:
            t = net.tracks[tid]
            k = min(2, len(t.p) - 1)
            v = (t.p[k] - t.p[0]) if end == 0 else (t.p[-1 - k] - t.p[-1])
            dirs[(tid, end)] = v / max(1e-9, float(np.hypot(*v)))          # into the track
        for (ta, ea) in legs:
            arrive = -dirs[(ta, ea)]                                        # travelling out of ta through the node
            for (tb, eb) in legs:
                if tb == ta:
                    continue
                c = float(np.dot(arrive, dirs[(tb, eb)]))
                dev = math.degrees(math.acos(max(-1.0, min(1.0, c))))
                if dev <= MAX_DEV_DEG:
                    succ[(ta, 0 if ea == 1 else 1)].append((dev, tb, 0 if eb == 0 else 1))
    return succ


def build(net, data, ext, goal_name, out_dir):
    succ = _successors(net)
    cost = state_costs(net)
    by_name = {}
    for s in data["stations"]:
        by_name.setdefault(s["name"], s["pos"])
    # distance to the goal for every (track, dir): Dijkstra backwards
    dist = {}
    if goal_name in by_name:
        g = np.array(by_name[goal_name])
        pred = defaultdict(list)
        for st, lst in succ.items():
            for _dev, tb, db in lst:
                pred[(tb, db)].append(st)
        heap = []
        for t in net.tracks.values():
            if float(np.hypot(t.p[:, 0] - g[0], t.p[:, 1] - g[1]).min()) < 150.0:
                for d in (0, 1):
                    dist[(t.id, d)] = 0.0
                    heap.append((0.0, t.id, d))
        heapq.heapify(heap)
        while heap:
            dd, tid, d = heapq.heappop(heap)
            if dd > dist.get((tid, d), float("inf")):
                continue
            for st in pred[(tid, d)]:
                nd = dd + cost[(tid, d)]
                if nd < dist.get(st, float("inf")):
                    dist[st] = nd
                    heapq.heappush(heap, (nd, st[0], st[1]))
    nxt, straight = {}, {}
    for st, lst in succ.items():
        s0 = min(lst)
        straight[f"{st[0]}:{st[1]}"] = [s0[1], s0[2]]
        best, bc = None, float("inf")
        for dev, tb, db in lst:
            if (tb, db) in dist:
                c = dist[(tb, db)] + cost[(tb, db)]
                if c < bc:
                    best, bc = (tb, db), c
        nxt[f"{st[0]}:{st[1]}"] = list(best) if best is not None else [s0[1], s0[2]]
    tracks = {}
    for t in net.tracks.values():
        ix = getattr(t, "kept", np.arange(len(t.p)))
        # mode (0 ground, 1 deck, 2 tube) and layer: for the road bake, which fits the roads to the tracks (roadnet.rails)
        tracks[str(t.id)] = {"pts": [[round(float(t.p[i, 0]), 2), round(float(t.p[i, 1]), 2), round(float(t.z[i]), 2)] for i in ix],
                             "mode": int(t.mode), "layer": int(t.attrs.get("layer", 0) or 0)}
    out_dir.mkdir(parents=True, exist_ok=True)
    # succ: every track that can follow, the straightest first; cost: [dir 0, dir 1] per track.
    # With these the simulator sets the switches towards any station (DriveMode::route_to).
    succ_out = {f"{st[0]}:{st[1]}": [[tb, db] for _dev, tb, db in sorted(lst)] for st, lst in succ.items()}
    cost_out = {str(t.id): [round(cost[(t.id, 0)], 1), round(cost[(t.id, 1)], 1)] for t in net.tracks.values()}
    json.dump({"schema_version": 2, "goal": goal_name, "rail_top_m": 0.172, "tracks": tracks, "next": nxt, "straight": straight,
               "succ": succ_out, "cost": cost_out}, open(out_dir / "tracks.json", "w"))
    # stations: the tracks at a platform, one entry per chain
    plats = [g for c in (0, 1) if ext.plat[c] is not None for g in shapely.get_parts(ext.plat[c])]
    ptree = shapely.STRtree(np.array(plats, dtype=object)) if plats else None
    chain_of = {}
    for ci, ch in enumerate(rnet.chains(net)):
        for tid, _r in ch:
            chain_of[tid] = ci
    stations = []
    for s in sorted(data["stations"], key=lambda q: q["name"]):
        pos = np.array(s["pos"])
        best = {}                                   # chain -> (distance, track, station index)
        for t in net.tracks.values():
            if t.attrs["service"] in ("yard", "spur", "crossover"):
                continue
            d = np.hypot(t.p[:, 0] - pos[0], t.p[:, 1] - pos[1])
            k = int(np.argmin(d))
            if d[k] > 350.0:
                continue
            # not on the last metres of a track (a terminus: the station's node lies at the buffer stops)
            room = min(35.0, t.length / 2.0)
            k = int(np.clip(k, np.searchsorted(t.s, room), max(np.searchsorted(t.s, room), np.searchsorted(t.s, t.length - room, side="right") - 1)))
            at_platform = ptree is not None and len(ptree.query(shapely.Point(t.p[k]), predicate="dwithin", distance=4.5)) > 0
            # a running track at a platform, or (OSM maps many platforms as relations, which are
            # not read) any running track that passes the station's node within 60 m
            if not at_platform and d[k] > (60.0 if t.attrs["service"] == "" else 25.0):
                continue
            c = chain_of.get(t.id, -t.id - 1)
            if c not in best or d[k] < best[c][0]:
                best[c] = (float(d[k]), t, k)
        if not best:
            continue
        entries = []
        for _d, t, k in best.values():
            d0, d1 = dist.get((t.id, 0), float("inf")), dist.get((t.id, 1), float("inf"))
            fwd = d0 <= d1
            tang = np.array([t.nl[k, 1], -t.nl[k, 0]]) * (1.0 if fwd else -1.0)
            entries.append({"e": round(float(t.p[k, 0]), 2), "n": round(float(t.p[k, 1]), 2), "z": round(float(t.z[k]), 2),
                            "heading": round(math.degrees(math.atan2(tang[0], tang[1])) % 360.0, 1), "ref": t.attrs.get("track_ref", ""),
                            "under": t.mode == rnet.TUBE, "to_goal": bool(min(d0, d1) < float("inf")), "track": t.id})
        # numbered across the station where OSM has no track number
        ax = np.array([math.cos(math.radians(entries[0]["heading"])), -math.sin(math.radians(entries[0]["heading"]))])
        entries.sort(key=lambda q: (q["under"], float(np.dot(np.array([q["e"], q["n"]]) - pos, ax))))
        for i, q in enumerate(entries):
            q["label"] = q["ref"] if q["ref"] else f"{i + 1}*"
        stations.append({"name": s["name"], "e": round(float(pos[0]), 1), "n": round(float(pos[1]), 1),
                         "elevation_m": round(float(np.mean([q["z"] for q in entries]))), "tracks": entries})
    # which stations a train can reach from each track without reversing: the welcome
    # screen offers only those as its destination. A station nothing leads to and
    # that leads nowhere (a fragment of a line at the edge of the bake) is left out.
    pred = defaultdict(list)
    for st, lst in succ.items():
        for _dev, tb, db in lst:
            pred[(tb, db)].append(st)
    for s in stations:
        for q in s["tracks"]:
            q["reach"] = []
    reached = set()
    for gi, goal in enumerate(stations):
        seen = {(q["track"], d) for q in goal["tracks"] for d in (0, 1)}
        stack = list(seen)
        while stack:
            cur = stack.pop()
            for p in pred[cur]:
                if p not in seen:
                    seen.add(p)
                    stack.append(p)
        for si, s in enumerate(stations):
            if si == gi:
                continue
            for q in s["tracks"]:
                if (q["track"], 0) in seen or (q["track"], 1) in seen:
                    q["reach"].append(goal["name"])
                    reached.add(goal["name"])
    stations = [s for s in stations if s["name"] in reached or any(q["reach"] for q in s["tracks"])]
    for s in stations:
        s["tracks"].sort(key=lambda q: -len(q["reach"]))      # the tracks that lead somewhere first
    json.dump({"schema_version": 2, "goal": goal_name, "stations": stations}, open(out_dir / "stations.json", "w"), ensure_ascii=False)
    return len(tracks), len(stations)
