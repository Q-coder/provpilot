# Road kit and how OSM roads are built from it

Status 2026-12-05: baked and viewed on the Kloten test box
(`2681000 1252000 2689000 1260000`) in the test region clone. Not yet the
bake the editor or the release uses.

## Three pieces

| where | what |
|---|---|
| `scripts/road_kit/kit.py` | The kit core, pure Python: dimensions, road **styles** (cross-section recipes), the `Plan` compositor, markings, guardrail. |
| `scripts/road_kit/generate_roadkit.py` | Builds the kit **elements** in Blender from the core: `scenery/roads/roadkit_eu/RoadKit_EU.blend`, `glb/*.glb`, `roadkit.json`. The catalogue: what a style or an element looks like, checked for stacked faces. |
| `scripts/roadnet` | Builds the **roads of the scenery** from OSM with the same core (`mapping.py` picks the style, `emit.py` draws). Topology, plan geometry and heights are described in `ROAD_PARTS.md`. |

The scenery is not assembled from the rigid GLB elements: a 50 m straight or
a 90 degree curve fits no real road. The bake draws every road with the code
that draws the elements, straight in (along, left) coordinates, and bends it
along the real alignment and height profile. A roundabout or a junction is
the kit's roundabout or junction on the real legs. The Blender elements and
the baked roads therefore cannot drift apart: both come from `kit.py`.

## How a surface is made

A part (a stretch of road, a junction, a roundabout) is a `Plan`: polygons in
painter's order, each with a material and a height. `Plan.build` overlays
them and keeps the polygon painted last at every spot, so there is one
surface layer: paint is cut into the asphalt, a kerb or parapet is a height
step with a generated wall. Nothing lies on top of anything else inside a
part. Parts meet in ports that take their points from the same
cross-section. Outside the pavement (verge, kerb, sidewalk, guardrail) a
part gives way where another pavement is near: each takes half of the gap.

In the tiles, paint is shader kind 6 like the asphalt (own vertex colour):
the ground query skips kind 17, and a car must not fall through a line that
is part of the surface.

## OSM -> kit (`scripts/roadnet/mapping.py`)

### Road class -> style

| OSM `highway` | condition | style | section |
|---|---|---|---|
| `motorway`, one-way `trunk` | | `motorway` | one carriageway: 0.5 strip, n x 3.75 lanes (default 2), 2.5 hard shoulder + 0.5, verges with guardrails |
| `motorway_link`, `trunk_link` | | `ramp` | 5.0 m, edge lines; 2 lanes: 2 x 3.5 |
| two-way `trunk`, `primary` (+ link) | not built-up | `main` | 2 x 3.25 + margins = 7.0 m, edge lines, centre dash 6 / 6 |
| `secondary` (+ link) | not built-up | `country` | 6.5 m, edge lines, centre dash (the kit's country road) |
| `tertiary` (+ link) | not built-up | `minor` | 6.0 m, centre dash, no edge lines |
| `primary` .. `tertiary` | built-up | `urban` | 2 x 3.0 m, kerbs, sidewalks, centre dash 2 / 4 |
| `unclassified` | not built-up | `lane` | 5.0 m, no lines, 1 m verge |
| `unclassified` | built-up | `residential` | |
| `residential`, `living_street` | | `residential` | 5.5 m, kerbs, sidewalks, no centre line |
| `service` | only with `--classes all` | `service` | 3.5 m, no lines |

**Built-up** = a mapped sidewalk (`sidewalk=both/left/right`), `lit=yes` or
`maxspeed` of 50 or less on the way.

### Tags on the way

| tag | effect |
|---|---|
| `lanes` | lane count (not for `residential`, `lane`, `service`: those are a width). Two-way with 4 or more: solid centre line, dashed lane lines |
| `oneway` | one-way section: lanes added or dropped on the right, left line stays |
| `sidewalk` | `both` / `left` / `right`: which sides get a sidewalk; `no` / `separate`: kerb and a grass strip; not mapped: both (a `living_street`: none) |
| `bridge` | deck with kerb and parapet instead of the style's outside, fascia and soffit, abutment walls, wall piers every 30 m on decks longer than 45 m (none where a road passes below) |
| `tunnel` | 60 m and longer: a tube (see Tunnels); shorter (underpass, building passage): open road |
| `junction=roundabout` | a ring that fits a circle up to 45 m radius becomes a kit roundabout: verge, edge lines, give-way teeth on every entry, splitter islands on two-way legs, apron, kerb and grass island |
| `layer` | which road is above at a crossing without a node (5.6 m clearance) |

### Nodes

| node `highway` | effect |
|---|---|
| `traffic_signals` at or within 35 m of a junction | every arriving leg gets a stop line; kerbed legs get a zebra |
| `stop`, `give_way` within 35 m of a junction | stop line / give-way teeth on that leg |
| `crossing` (not `crossing=no/unmarked`) | zebra: at the junction's mouth when within 22 m of it, else across the road where it is mapped |

Without such nodes a junction of three or more legs is ruled by class: when
two legs share the best class they are the through road, and every leg of a
lower class gets give-way teeth. Legs of equal class get nothing (priority
to the right). Lines are drawn on the arriving lanes only.

### Tunnels

A tunnel of 60 m or more (`mapping.MIN_TUBE_M`, over consecutive tunnel
spans of an edge) is a **tube** per OSM way, as OSM maps it: one tube per
carriageway. Kit: `road_section(..., tunnel=True)` (no hard shoulder, a
1 m walkway 0.25 m high on both sides), `kit.tunnel_tube` (wall panels to
3 m, vault, two light bands, optionally the outer shell with earth banks)
and `kit.tunnel_portal` (portal wall around the mouth). Blender elements:
`RW_Tunnel_Motorway_2/_3`, `RW_Tunnel_Main`, `RW_Tunnel_Ramp` and a
`RW_Tunnel_Portal_*` for each.

In the bake (`emit.py`):

- The tube's height runs freely between its portals (`heights.py`); a road
  crossing above keeps 7.5 m over the tunnel roadway.
- A portal wall stands at both ends of a tube, unless the tube goes on in
  another edge or ends with the box.
- A junction whose legs all arrive in a tube (a slip road inside a tunnel:
  the A4 at Schaffhausen) is a chamber (`layout.junction_in_tube`,
  `emit.plan_chambers`, `emit.emit_chamber`). A slip road joins at a few
  degrees, so the two tubes run into each other for tens of metres: the
  chamber reaches along every leg until the tubes are apart (0.5 m of rock
  between their shells and room for both walkways); there the legs draw only
  their floor. The chamber has walls 1 m outside the pavements with the
  walkway between, a ceiling over the crown of its widest tube that follows
  the road's height, a wall over the vault of each tube that opens into it,
  and the tubes' lamp bands under the ceiling. Such a junction cuts no
  corridor into the terrain; where little ground lies over it the outside
  shows like a tube's (shell, lid, terrain cut-out).
- Where less than 2 m of ground lies over the tube (always the first 12 m
  behind a portal, 35 m further along the tube than measured) the tube
  **shows**: its shell is drawn with a lid that follows the terrain where
  the terrain is higher, covered with earth and banks where it is lower.
  The base terrain is a 31 m grid: at many portals the hill starts later
  than in reality and the tube lies as a green mound in front of it.
- Over these stretches the terrain is **cut out**. The terrain is a height
  grid and cannot open; the bake writes `roads/terrain_holes.json`
  (`{"holes": [[ae, an, be, bn, half_width], ...]}`, rectangles along the
  tube), `S3DTileManager` gives the tiles they touch
  `terrain_hole.gdshader`, which discards the fragments inside (up to 96
  rectangles per tile). The far chunks are not cut.
- A terrain tile's **skirts** (walls of 20 m and more hanging from its
  edges against cracks) reach a tube that lies deeper than the cut-outs:
  where a tube passes under a tile edge the bake lists a rectangle with a
  negative half width, which cuts skirts only (`UV2.x = 1`, `s3d_tile.cpp`).
  No trees are planted in a cut-out or on the 8 m beside it
  (`S3DVegetationManager.terrain_hole_paths`).
- Inside, the surfaces are shader kinds 18 (roadway, walkway, paint), 19
  (wall, vault) and 20 (lamp): lit by the lamps, not by the sun, and not
  pulled towards the camera like the other road geometry (a tube inside a
  hill must stay behind the hill).
- Walls: while the car is on tunnel floor, `DriveMode` refuses a move that
  puts a leading corner where there is neither tunnel floor nor road
  surface; the car scrapes along the wall. The orbit and chase cameras are
  kept over tunnel floor and under the wall's top (`CameraRig::confine`).
- The car: `S3DRoadManager.tunnel_floor_at` answers with kind 18 only;
  `WorldScenery::ground_height_below` returns it before it looks at the
  terrain, so inside a tube the roadway is the ground whatever lies above.

### Not mapped yet

Turn lanes and lane arrows, traffic light and street light props (the kit
has them as elements), bus lanes and cycle lanes, tram tracks, the concrete
median barrier (each carriageway has guardrails on both sides instead),
`surface` (everything is asphalt), tunnel furniture (signs, niches,
fans). A junction inside a tunnel is a plain chamber with a flat ceiling,
not a vaulted cavern; the kit has no Blender element for it yet.

## Running

Kit elements (Blender, headless or through the open GUI):

```
blender --background --python scripts/road_kit/generate_roadkit.py
```

Roads of a box (see `ROAD_PARTS.md` for the test region):

```
cd scripts
../.venv/bin/python3 -m roadnet.bake --region switzerland-base \
    --region-dir /Volumes/Data1/provpilot/build/roadnet-test/Switzerland \
    --bbox 2681000 1252000 2689000 1260000 --corridor
```

`--classes major` leaves out the residential network, `--classes all` adds
service roads. The bake prints `pavement_m2`, `overlap_m2` (pavement of
different parts on top of each other at one level: the cases the planner
does not solve yet) and `triangles`. Kloten box, 2026-12-05: 2684 edges,
1432 junctions, 25 roundabouts, 2.9 km2 of pavement, 0.39 ha of it
overlapping, 1.6 M triangles, 112 MB of tiles, 64 s.

`roadnet.preview.render_tiles(T, box, png)` draws the baked meshes top-down
without the simulator.

Banks (the green strip from a part's edge down to the terrain, and the
earth beside a tube that shows) end short of every other part's pavement
(`Pavements.room`).

## Open

- Overlaps that remain (0.13 % of the pavement in the Kloten box):
  same-direction motorways running side by side are not moved apart, and
  23 of 102 ramp attachments do not fit their main road and end square on
  its edge.
- Junctions have no lane lines or turn arrows inside; a sidewalk ends at a
  junction corner when the neighbouring leg has none.
- The green banks from the road edge down to the terrain are still plain
  slabs.
- The editor's "Bake area" still runs `build_world_roads.py`; rails are not
  part of this bake; box seams are undefined (see `ROAD_PARTS.md`).
