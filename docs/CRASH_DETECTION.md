# Crash detection

`CrashMonitor` (`src/crash_monitor.cpp`), driven from `node_3d.gd`
(`_update_crash`), since 2026-11-15. Settings > Realism > Crash Detection
(`crash_detection`, default on for new installs).

## What counts as a crash

| Case | Rule | Message |
|---|---|---|
| Hard touchdown | sink rate at the first contact above `touchdown_sink_mps` (wheels first, default 6 m/s) or `airframe_sink_mps` (anything else first, 3 m/s) | Hit the ground at N ft/min |
| Airframe on the ground | a non-wheel contact down at more than 30 kt with over 15 deg of bank or the nose more than 3 deg down | Wing / Nose struck the ground |
| Overturned | any contact with over 60 deg of bank, or pitch below -45 / above 60 deg | Overturned on the ground |
| Water | any contact over the sea for half a second | Came down on water |
| Overstress | load factor beyond 1.5 x `g_pos` / `g_neg` for 0.3 s in the air | Structural failure at N g |
| Overspeed | indicated speed above 1.15 x `vne_kt` for 3 s (0 = not checked) | Structural failure at N kt |

A tail strike on rotation and a level belly landing are not crashes. The
limits are per aircraft in `aircraft.cfg`:

```
[limits]
    g_pos   7.33     # limit loads; the airframe fails at 1.5 x
    g_neg   -3.0
    vne_kt  450
    touchdown_sink_mps 6.0
```

A-10 7.33 / -3.0 g, 450 kt; MD-80 2.5 / -1.0 g, 340 kt; C172 3.8 / -1.52 g,
163 kt; PC-7 6.0 / -3.0 g, 270 kt; ASK 21 6.5 / -4.0 g, 151 kt. Defaults
without a section: 3.8 / -1.52 g, no speed check.

## What happens

With the checkbox on: the flight is frozen and a dialog names the reason, with
**Restart** (the same flight again) and **Resume** (stay at the scene); see
docs/LOGBOOK.md. Resume sets the aircraft down where it is, upright and at
rest, controls reset and gear down (`FlightSpawn::set_down_here`): left to
JSBSim's contact springs the wreck went on tumbling and crashed again and
again. Over water it is left alone and sinks. Test: `smoke_crash_resume`. With it off the reason is only printed to the log and the
flight goes on (over water the aircraft sinks, docs/SEA.md).

The monitor is quiet for 6 s after a flight starts and while the spawn pins
the aircraft, in slew mode and for ground vehicles.

## The rebound of a hard touchdown (always on)

JSBSim's contact springs return what a real airframe absorbs by bending and
breaking: an aircraft flown into the ground came back up, sometimes faster
than it arrived. After a first contact with more than 3 m/s of sink the
upward speed is capped for 1.5 s at 30 % of that sink rate (at least 0.8 m/s;
`JSBGodot::limit_climb_speed`). Normal landings and touch-and-goes are below
the threshold and untouched.

## A diverged flight model (always on)

On rare occasions an aircraft tumbling on the ground is fed by the contact
springs until JSBSim's state overflows (the HUD showed 9223372036854775807
knots and the sim froze, 2026-11-28). `JSBGodot` checks the state after every
sub-step: not finite, faster than 6000 ft/s, turning faster than 30 rad/s or
outside -5000 .. 400000 ft stops the stepping, keeps the last good pose on the
node and emits `fdm_diverged`. With crash detection on, the dialog comes up
("Aircraft destroyed"; Resume sets the aircraft down at the spot); with it off
the aircraft is set down at the spot right away. Both go through a normal
flight start on a flight model rebuilt from scratch (`model_tainted`).
Test: `smoke_fdm_divergence`.

Test: `probe_crash -- <id> <dive|g|land|drop> [detection 0|1]`.

## The ground under the aircraft (always on)

When the scenery's tile under the aircraft is gone for a moment (LOD change,
reload) the coarse globe answers the height query, tens of metres off: at
LSZH 463 m for 428 m, which lifted a standing aircraft 33 m into the air after
a Restart (2026-11-28). `TerrainElevation` keeps the precise ground in the FDM
while tiles stream; the globe takes over once the streamer has been idle for
3 s, the aircraft has moved 500 m on, or after 60 s.

## Open

- No damage model: nothing breaks off, gear does not collapse; a crash is the
  end of the flight or nothing.
- Collisions with buildings, trees and other objects are not detected (the
  FDM only knows the ground).
