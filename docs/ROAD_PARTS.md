# Roads from matching parts (`scripts/roadnet`)

Status 2026-11-29: first cut, baked and viewed on the Kloten box
(`2681000 1252000 2689000 1260000`) in a test region. Not yet the bake the
editor or the release uses; `build_world_roads.py` is unchanged.

Since 2026-12-05 the parts are drawn with the road kit: sections, markings,
kerbs, sidewalks, guardrails, roundabout and junction details come from
`scripts/road_kit/kit.py`, and `mapping.py` decides which OSM road gets
which kit style. That half is described in `ROAD_KIT.md`; this document
covers topology, plan geometry and heights.

## Why a new generator

`build_world_roads.py` draws one ribbon per OSM way and repairs the overlaps
afterwards (patches, blocks, cutters, node heights). OSM splits a road at
every tag change and every ramp, so the model itself is fragmented: 1491
ways in the Kloten box. `roadnet` first rebuilds the network, then generates
geometry in which **every square metre of pavement belongs to exactly one
part**, and parts meet in ports that share their two corner points. Nothing
is drawn over anything else, so there is nothing to repair.

## Pipeline

| module | step |
|---|---|
| `osm.py` | road ways of a box in LV95, cached as JSON |
| `graph.py` | topology: 1491 ways -> 438 edges, 190 junctions, 19 roundabouts, 90 attachments |
| `mapping.py` | OSM tags -> kit style, lanes, sidewalks; who gives way at a junction |
| `layout.py` | plan geometry of every part (widths from the kit section) |
| `heights.py` | one sparse least-squares height solve for the whole network |
| `emit.py` | meshes of every part, drawn as kit plans |
| `bake.py` | tiles, terrain corridors, manifest (same tile format, `S3DRoadManager` unchanged) |
| `preview.py` | top-down PNG of the plan, for checking without the simulator |

### Topology (`graph.py`)

- **Edge**: runs from one real node to the next. What changes along it
  (lanes, bridge, tunnel, class) is a span, not a new piece.
- **Attachment**: a one-way Y node (exit, entry, fork, merge). The main road
  runs through as one edge; the branch attaches to its side.
- **Junction**: vertices joined by edges shorter than 22 m are one junction
  (a dual carriageway crossing a road is one junction, not four). Short
  bridges are never contracted.
- **Roundabout**: a ring of `junction=roundabout` ways that fits a circle
  (radius up to 45 m); larger or non-round rings stay ordinary one-way roads.

### Parts (`layout.py`)

Every edge has stations every 5 m with four offsets across: pavement edge
left, edge line left, edge line right, pavement edge right. A one-way road
keeps its left edge line and gains or loses lanes on the right.

- **Attachment**: built in the main road's coordinates. The branch's last
  stretch is a curve that ends parallel to the main with its lane on the
  main's edge line (the tip). From the nose (where the two pavements
  separate) the main's pavement edge *is* the branch's outer edge, then the
  parallel lane, then the taper. The nose station is doubled; main and
  branch take their corners from the same points. Dashed lane line, outer
  edge line and gore chevrons are derived from the same offsets. A lane OSM
  counts into the main's lanes next to an attachment (deceleration lane,
  weaving lane) belongs to the attachment and runs as far as OSM says.
- **Carriageway separation**: opposite motorway carriageways move apart
  until a 2.5 m median fits between the pavements.
- **Junction**: every leg is cut back to a port; the pavement is one polygon
  through the ports with kerbs tangent to the legs' edges. A junction never
  backs into a bridge or tunnel.
- **Roundabout**: a fitted circle, an island, legs flared into the ring, all
  one polygon.

### Heights (`heights.py`)

Every station is an unknown in one system: stay near the terrain (not on
bridges), do not bend (stiffness by class), and the ties that make parts
fit: one height per junction and roundabout, a branch rides on its main's
surface where the pavements touch, an upper road clears a lower one by
5.6 m at every crossing without a node, grades held to a per-class maximum.
Cuttings and approach ramps are what the stiff profiles do under those
ties, not separate passes.

## Running

```
cd scripts
../.venv/bin/python3 -m roadnet.bake --region switzerland-base \
    --region-dir /Volumes/Data1/provpilot/build/roadnet-test/Switzerland \
    --bbox 2681000 1252000 2689000 1260000 --corridor
```

`--region-dir` is a copy-on-write clone of the region (terrain,
terrain_base, airports, vegetation) so test bakes do not touch the
installed scenery. Without it the bake writes the region's own `roads/` and,
with `--corridor`, its `terrain/` for the box. The Kloten box takes 7 s
(scipy is required).

## Open

- Rails are not baked (the old bake's tiles carry them).
- Junctions: no through markings; a two-way road splitting into two one-way
  roads makes a large paved wedge.
- Lane counts changing along a road taper on the right only; no lane
  arrows, no turn lanes.
- Tunnels are tubes with portals since 2026-12-06 (`ROAD_KIT.md`, Tunnels).
- Same-direction parallel roads (collector lanes) are not separated.
- A box is solved on its own: the seam to a neighbouring box is not yet
  defined (needed before a country-wide bake).
- Ways sidecars are empty, so the editor's Pick finds nothing in these
  tiles; the editor's Bake area still runs the old script.
- Tuning by driving: stiffness and grade limits in `heights.py`, lane and
  taper lengths in `layout.plan_attachment`.
