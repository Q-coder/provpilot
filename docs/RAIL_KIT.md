# Rail kit and how the railways are built from it

Status 2026-12-06: kit built in Blender (43 elements); the lines Schaffhausen -
Bülach - Zürich HB, Schaffhausen - Winterthur - Zürich and Bülach - Winterthur
baked into the test region clone (`roadnet-test/Switzerland/rails`).

The railway counterpart of `ROAD_KIT.md`, made the same way.

## Three pieces

| where | what |
|---|---|
| `scripts/rail_kit/railkit.py` | The kit core, pure Python on top of `road_kit/kit.py` (`Plan`, `Sink`): dimensions, track drawing, turnout geometry, platforms, catenary, tunnel lining and portal, deck, arches, truss, props. |
| `scripts/rail_kit/generate_railkit.py` | Builds the kit **elements** in Blender: `scenery/rails/railkit_eu/RailKit_EU.blend`, `glb/*.glb`, `railkit.json` (ports, bounds, dimensions). |
| `scripts/railnet` | Builds the **railways of the scenery** from OSM tracks and swissTLM3D heights with the same core. |

As for the roads, the scenery is not assembled from the rigid GLBs: the bake
draws with the code that draws the elements, along the real alignment.

## How a track is made

A railway is drawn as a `Plan` (see `ROAD_KIT.md`): polygons in painter's
order, overlaid into one surface layer. A track is a ballast bed (3.8 m
crown, so neighbouring tracks at 3.8 m share one bed), a sleeper band and two
rails; the rails are regions 0.172 m high, their flanks are the generated
walls. Tracks are drawn along a `Path` (straights and arcs). **Where paths
run into each other the overlay joins them**: a turnout is a straight path
and an arc drawn into the same plan, its blades and frog are the union of the
two routes' rails; a crossover, a diamond and a double slip are made the same
way. Nothing is stacked.

Heights are metres over the **sleeper top** (z = 0); the rail top is 0.172.

Dimensions (Swiss standard gauge practice): gauge 1.435 m, UIC 60 rail,
concrete sleepers 2.6 m every 0.6 m, track centres 3.8 m, ballast slope
1 : 1.5; turnouts EW 300-1:9, EW 185-1:9, EW 500-1:12 (arc, then straight);
contact wire 5.3 m over the rails, messenger 1.4 m above it at the supports,
masts 3.0 m from the axis, spans up to 50 m (shorter in curves: the wire's
chord stays within 0.35 m of the axis); platforms 0.55 m over the rails, edge
1.65 m from the axis, white safety line; tunnel walls 2.9 m beside the outer
track axes, springing 3.6 m, crown 6.5 m, one vault from wall to wall.

## Elements (`RR_*`)

| group | elements |
|---|---|
| track | `Straight_Single`, `Straight_Double`, `Straight_Single_Plain` (no catenary), `Curve_Single_R300`, `Curve_Double_R300`, `Curve_Single_R190`, `Curve_Double_R600` |
| turnouts | `Switch_L/R_300`, `Switch_L/R_185`, `Switch_L/R_500`, `Crossover_L/R`, `Crossover_Scissors`, `Diamond`, `Double_Slip` |
| ends | `Buffer_Stop`, `Level_Crossing` (7 m road, barriers) |
| tunnels | `Tunnel_Single`, `Tunnel_Double`, `Tunnel_Portal_Single`, `Tunnel_Portal_Double` |
| bridges | `Bridge_Single/Double` (girder deck, wall pier), `Viaduct_Single/Double` (masonry arches), `Bridge_Truss_Single/Double` (steel through truss) |
| stations | `Station_Side` (two side platforms, roofs, gantry), `Station_Island`, `Station_Building`, `Platform_Shelter` |
| props | `Catenary_Mast`, `Catenary_Portal_2`, `Catenary_Portal_4`, `Signal_Main`, `Signal_Dwarf`, `Switch_Motor`, `Relay_Cabinet`, `Barrier` |

Ports are in `railkit.json` and in each object's `railkit_ports` property:
position, heading out of the element, section (`single`, `double` = two
tracks 3.8 m apart about the port, `main` = the road of the level crossing).

The generator reports faces that lie on each other per element. What is left:
back-to-back slivers under a millimetre at the blade tips of the turnouts
and props whose parts touch (a lamp on its board).

## OSM and swissTLM3D -> railways (`scripts/railnet`)

| module | what |
|---|---|
| `osm.py` | `railway=rail` ways (every track is its own way), switch / crossing / buffer stop / level crossing / signal nodes, platforms, station buildings and roofs, station names. Several PBF files can be read (the line through Jestetten lies in Germany). |
| `net.py` | Ways cut at the nodes where tracks meet -> **tracks** (all ground, all deck or all tube, as OSM splits them), splined through their neighbours and sampled every 5 m. `select` keeps the tracks within `--reach` of the cheapest path through the named stations. `chains` joins tracks that run on into each other. |
| `heights.py` | Heights from **swissTLM3D** (`tlm_oev_eisenbahn` is 3D, on bridges and in tunnels too): every station takes the nearest TLM line of its level; the terrain only where TLM has nothing. One least-squares solve: smooth profiles, one height per node, tracks side by side level with each other. |
| `emit.py` | The meshes (below). |
| `corridors.py` | The terrain corridors of the road bake and the rail bake on one terrain (below). |
| `bake.py` | The command. |

### Meshes

Tracks run into each other, share beds and pass platforms, so the railway is
not drawn track by track. The world is cut into **cells of 128 m**; in a cell
all tracks of one level (near each other in plan, within 2.5 m in height)
are one plan in world coordinates, draped over a height field made from the
tracks' profiles (a track's own height under it, blended between tracks).
Cells meet in their straight edges.

- **ground**: beds (gaps up to 3 m between crowns are closed), platforms,
  sleeper bands, level crossing pads, rails; along the outer boundary the
  ballast slope and a bank into the terrain.
- **deck** (`bridge`): the same in a ballast trough with walkways and
  parapets, fascia and soffit. Under a group of parallel decks: abutments,
  wall piers every 28 m where the deck is 2.5 m or more over the ground and
  no track passes below; `bridge=viaduct` gets masonry arches,
  `bridge:structure=truss` the through truss.
- **tube** (`tunnel=yes`): slab floor, rails, walls along the envelope of
  the tracks and the platforms (an underground station is a hall), the vault
  from wall to wall. Where less than 2 m of ground lies over it (always
  behind a portal) the shell is drawn with a lid that follows the terrain,
  and the terrain is cut out (`rails/terrain_holes.json`, as for the road
  tunnels). Mouths side by side share one portal wall, raised to the
  terrain behind it.
- **platforms**: OSM areas (lines are widened to 3.6 m), grown to the edge
  1.65 m from the nearest track and cut back to it, edge stones and safety
  line. `building=roof` over a platform is a roof slab on columns; a roof or
  station building over tracks is a hall roof above the catenary; other
  station buildings within 40 m of a track are boxes from their footprint.
- **catenary** along the chains of electrified tracks: masts on the side
  with room (away from the neighbouring track), gantries where both sides
  are taken (the masts stand at the first free spots, up to 26 m out),
  wires only where neither fits (the throat of Zürich HB) and in tunnels.
- **signals** (main: mast signal, minor: dwarf) left of the track,
  **buffer stops** at their nodes.

### Clearances (2026-12-09)

Nothing may stand in a track. What the bake does about it:

- **Heights** (`heights.py`): a track passing over another (within 4.5 m in
  plan) keeps 6.6 m over a tube and 6.9 m over an open track, sleeper top to
  sleeper top. TLM has the tight boxes of the real flyovers (5.3 m at
  Oerlikon); the solve holds the pairs that come out closer and solves again.
- **Tube under a track**: its stations there are all kept, the vault is cut
  to a flat ceiling 0.75 m under that track's sleeper top and the lid stays
  under its bed.
- **Mouths**: tubes side by side end in one plane (`align_mouths`: the first
  metres of the track leaving the shorter tube become tube, a new track in
  the graph). A portal wall's wing ends 2.3 m before a track passing beside
  it; mouths with an open track between them get a wall each. Tubes side by
  side are hooded together.
- **Tube envelope**: the union of the tracks' strips, closed over gaps up to
  0.6 m; a wall stands only where the envelope ends (not in a seam between
  strips at a switch). Tube groups on both sides of an underground platform
  are one hall. The legs of a switch end across one line
  (`fix_end_normals`), so strips leave no wedges.
- **Banks** end 2.3 m before a lower track (a ramp beside the line).
- **Viaducts**: a pier keeps 2.3 m off every track below; the arch over
  those tracks is as wide as they need and flat (sprung 5.6 m over the
  ground). Girder piers likewise. A deck leaves the bed of a ground track
  beside it free (bridge ends of neighbouring tracks are staggered).
- Masts, gantry posts and signals ask a 1 m sampling of all tracks
  (`Stations`) for room.

In the tiles the bed is shader kind 8 (the sleepers are drawn by the shader
into the sleeper band: |UV.x| < 1.3), the rails kind 9, platforms kind 6,
structures 7 / 17, tunnels 18 - 22. Inside a tube there is no ballast: a slab
track.

### Terrain

`--corridor` makes the ground follow the tracks (0.35 m under the sleeper
top). The road bake and the rail bake each start from `terrain_base` on the
tiles they touch, so each **saves its corridors**
(`<region>/terrain_corridors/roads.pkl`, `rails.pkl`) and **replays the
other's** on the tiles it writes: a tile is base + roads + rails, whoever
wrote it last.

### Runtime

The rail tiles are road tiles in their own directory: `<region>/rails/`
with a manifest of its own. `SettingsStore` adds it to the road paths
(`S3DRoadManager` draws every manifest it is given; the tile manager and the
vegetation read `terrain_holes.json` from each).

### The train ride (alpha)

`railnet/graph.py` writes two more files into `rails/`:

- `tracks.json`: every track as a polyline (E, N, sleeper top) and, for
  every (track, direction of travel), the track that follows: `next` with
  the **switches set towards the goal station** (`--goal`, default Zürich
  Hauptbahnhof; the cheapest way there, a train never turns more than 30
  degrees at a node) and `straight` with every switch straight on.
- `stations.json`: the stations with their platform tracks (OSM track number
  where mapped, else numbered across the station and marked `*`), each with
  the point where a train stands and the heading towards the goal.

`tracks.json` also carries what can follow every (track, direction) (`succ`)
and a cost per (track, direction) (`cost`): the length, more on sidings and
yard tracks, and 1.6 times on the **right-hand track of a double line**
(Swiss trains keep left: the other running track lies on the right of the
direction of travel).

In the simulator: with the locomotive selected the welcome screen lists the
stations instead of the airports, the tracks instead of the runways and a
**To** picker with the destination; the start button reads **Drive!** (for
the car too). `DriveMode::route_to` sets every switch towards the
destination's platform tracks (cheapest way with the costs above, never more
than 30 degrees at a node) and the locomotive faces the way that leads
there. During loading and the intro zoom the train already stands on its
track with its coaches (`DriveMode::place`). W accelerates, S slows down, and **with no key the train keeps its
speed** (2026-12-09). S stops at a stand; released and pressed again it backs
up, and W stops a train that is backing up. B is the emergency brake. Forward it follows the route, backwards every switch is straight on.
It stands on its two bogie pivots on the rail top and **stops with its
buffers 2 m before the end of a track** (a buffer stop). The HUD shows the
destination, "Arrived" on one of its tracks. Test:
`tests/smoke_train_ride.tscn`.

The map (N) follows the vehicle: **RAIL MAP** for a train (running lines
black, sidings grey, stations with names, the route ahead red), **ROAD MAP**
for a car (`roads/roadmap.json`, written by the road bake: motorways and
trunk roads orange, main roads yellow, the rest white, fewer classes the
wider the view), the aviation map for aircraft.

Bake details that came from the first rides: a buffer stop's beam faces the
train with the braces behind it; where a line ends (a dead end) the wires
end on an **end post** with a stay, 4 m beyond the track (`rk.anchor_post`,
kit element `RR_Catenary_End_Post`); a station's start point keeps 35 m from
the end of its track.

**S-Bahn train.** `scripts/rail_kit/generate_dpz.py` builds the Zürich S-Bahn
double-deck unit (SBB DPZ) in the same manner, after a photo: the locomotive
Re 450, the coaches B and AB and the control car Bt (1400 - 1900 triangles
each) -> `aircraft/re450/model/` (`re450.glb`, `dpz_b.glb`, `dpz_ab.glb`,
`dpz_bt.glb`; three copies like every aircraft folder). It is the vehicle
`re450` of the welcome screen and the scheduled S-Bahn. `wagon_model` may be
a comma list: one coach each, in that order. The shared parts of the rolling
stock generators (mesh sink, roof, gangway, buffers, bogie, pantograph,
export) are in `scripts/rail_kit/stock.py`. A vehicle's front is Blender -Y
(the GLB's +Z); the control car's cab is at +Y, the unit's tail.

**DB railcar.** `scripts/rail_kit/generate_br641.py` builds the DB class 641
diesel railcar (Alstom Coradia A TER, 28.9 m, 1776 triangles) after a photo:
the body as side plans, the two raked noses as a loft between sections
(`stock.loft`). -> `aircraft/br641/model/br641.glb`, the vehicle `br641` of
the welcome screen (no `[train]` section: no coaches). No scheduled train
uses it yet.

**Coaches.** `scripts/rail_kit/generate_wagon.py` builds a stylized low
poly SBB EW IV 1st class coach (1794 triangles, flat colours, recessed
windows and doors as kit plans, ribbed roof, gangways, buffers, two bogies)
after gery's image-to-3D model, at the real size: `aircraft/re44/model/ew4.glb`
(metres, length along Z, origin on the rail top). `[train]` in the
locomotive's `aircraft.cfg` (`wagon_model`, `wagons`, `wagon_length_m`,
`wagon_bogie_m`) couples them: `node_3d.gd` loads the GLB once and instances
it, `DriveMode::get_car_transform` puts each on its bogie pivots along the
**trail** (the tracks the locomotive ran through), so the coaches take the
switches the locomotive took, and the train backs up along the same way. At
a terminus the locomotive starts far enough up the track for the last coach
to clear the buffer stop.

A train does not reverse on its way, so not every station can be reached
from every track. `stations.json` lists per track the stations it leads to
(`reach`); the **To** picker offers only those, the track picker says how
many there are, and a station on a fragment of a line (nothing leads to it,
it leads nowhere) is left out. Where there is no way after all, the HUD says
"No way to ..." instead of running straight on. A station's tracks are the
running tracks at a platform or within 60 m of the station's node (OSM maps
many platforms as relations, which `osm.py` does not read: Winterthur).

Not yet: signals that mean anything, speed limits, a cab view of
its own, setting a switch by hand while riding, sound.

## Running

Kit elements (Blender, headless or through the open GUI):

```
blender --background --python scripts/rail_kit/generate_railkit.py
```

Railways (2 minutes for the 455 km below once the OSM extract is cached; the first read of the two PBF files takes 3 minutes):

```
cd scripts
../.venv/bin/python3 -m railnet.bake --region switzerland-base \
    --region-dir /Volumes/Data1/provpilot/build/roadnet-test/Switzerland \
    --bbox 2674000 1244000 2702000 1288000 --corridor \
    --pbf /Volumes/Data1/scenery_in_world/osm/switzerland-latest.osm.pbf \
    --pbf /Volumes/Data1/scenery_in_world/osm/germany-latest.osm.pbf \
    --route "Schaffhausen,Bülach,Zürich Oerlikon,Zürich Hauptbahnhof" \
    --route "Schaffhausen,Winterthur,Effretikon,Zürich Flughafen,Zürich Oerlikon" \
    --route "Effretikon,Wallisellen,Zürich Oerlikon" --route "Bülach,Winterthur"
```

A country's whole network plus a line abroad: `--home` with `--route` builds
every track of the first `--pbf` and, of the others, the tracks along the
routes. Switzerland with the Hochrhein line Schaffhausen - Waldshut - Basel
Bad (German territory, heights from the terrain where swissTLM3D ends):

```
../.venv/bin/python3 -m railnet.bake --region switzerland-base \
    --region-dir <region> --bbox 2480128 1070080 2837504 1300480 --corridor --home \
    --pbf .../switzerland-latest.osm.pbf --pbf .../germany-latest.osm.pbf \
    --route "Schaffhausen,Erzingen (Baden),Waldshut,Bad Säckingen,Rheinfelden (Baden),Basel Badischer Bahnhof" \
    --route "Rafz,Lottstetten,Jestetten,Neuhausen Rheinfall,Schaffhausen" \
    --route "Thayngen,Bietingen,Gottmadingen,Singen (Hohentwiel)" \
    --route "Kreuzlingen,Konstanz" \
    --route "Basel Badischer Bahnhof,Riehen Niederholz,Riehen,Lörrach Hauptbahnhof"
```

Tracks that were not kept but join two kept ones over less than 3 km are kept
too (`net._links`): the German half of the Rhine bridge from Koblenz, which
ends in a bay track at Waldshut and so lies on no route. The whole network is
about 51,000 tracks and 47,000 cells: 80 minutes and up to 50 GB of memory,
so nothing else should run beside it.

A line closed for renewal (`railway=construction` + `construction=rail`: the
Hochrhein line during its electrification, until mid-2027) counts as track.
Narrow gauge lines (`railway=narrow_gauge`: RhB, MGB, MOB ...) are not read.

Roads of the whole region, box by box and several at a time (each box owns
its tiles and is baked with 1.5 km of the roads around it, so the seams
agree; a stopped run goes on where it was):

```
../.venv/bin/python3 -m roadnet.bake_all --region switzerland-base \
    --region-dir <region> --pbf .../switzerland-latest.osm.pbf --jobs 10
```

`--only E0 N0 E1 N1 --out DIR --preview PNG` bakes one box into a scratch
directory and draws it top-down (10 s once the OSM extract is cached).

## Open

- Roads fit themselves to the tracks (see "Roads and railways"), but a road
  under a track on the ground has no underpass structure: it dives under
  the terrain of the track.
- Arches and piers do not look at roads or water below them (tracks: see
  "Clearances").
- A dead-end tube (the bake's net ends inside a tunnel) is closed by a wall.
- The turnouts of the bake have no check rails, point machines or long
  bearers (the kit elements have them); sleepers of two tracks overlap in a
  turnout.
- Curves have no cant.

## Roads and railways (2026-12-09)

The railway's heights come from swissTLM3D and are the authority; the road
bake fits the roads to them. Order: **rail bake, road bake, rail bake** (the
first writes the track heights, the last draws lids and portals on the
final terrain; then the timetable).

- `rails/tracks.json` carries `mode` (0 ground, 1 deck, 2 tube) and `layer`
  per track. `scripts/roadnet/rails.py` reads it.
- `roadnet/heights.py`: where a road crosses a track, by their levels
  (layer, bridge, tunnel): a road **over** keeps 7.6 m over the sleeper top
  (7.8 m over a rail tube), a road **under** stays 6.6 m below it (9.0 m for
  the roadway of a road tube), the **same level** is a level crossing: the
  roadway lies in the rail top. Over / under are held only where the solve
  came out too close.
- `roadnet/emit.py`: the track beds are obstacles like other pavements:
  verges and banks end before them.
- Terrain: a rail corridor caps every terrain pixel around the bed
  (`cap_cells=1.45` in `bwr.bake_corridor`, in both bakes' replays), so the
  31 m grid cannot rise over a track because a road or a slope lies beside it.
- A roof or building over tracks that touches no platform (a tunnel relief
  shaft, a loading plant) is not drawn: it would hover.

## Scheduled trains (RailTraffic)

Every train of the public timetable runs over the baked tracks by the clock,
whatever the user flies or drives.

- **Bake:** `scripts/railnet/timetable.py` reads a GTFS feed (the Swiss one of
  opentransportdata.swiss, "Fahrplan (GTFS2020)", free, about 300 MB) and the
  bake's `tracks.json`, and writes `rails/timetable.json`. A stop belongs to
  the bake when a baked track passes its platform; the train takes the track
  at that platform. A leg between two neighbouring stops is routed over the
  track graph (left-hand running as for the driven train) and kept when the
  way fits the timetable's time. A leg that does not fit is tried again from
  and to any track at the two platforms (a stop point sits on the platform; at
  an island platform the nearest track can be the wrong one), then to any
  platform of the station it arrives at. A line whose timetable ends before
  the feed does with nothing else calling at its stops from then on (the DB
  line Basel Bad - Waldshut, delivered for a part of the year) repeats its
  last week to the end.

      cd scripts && ../.venv/bin/python3 -m railnet.timetable \
          --rails-dir <region>/rails --gtfs /path/gtfs_fp2026_xxxx.zip

  The feed's rows are cached beside the zip (`.railnet.pkl`); the feed is
  valid for one timetable year and is republished weekly.
- **Runtime:** `src/rail_traffic.cpp`. A train is not a node: its place
  follows from the time (the leg, then accelerate / cruise / brake to arrive
  on time). Trains within 6 km of the camera are drawn, all vehicles of a
  kind by one MultiMesh per mesh, without shadows; the detailed locomotive
  only within 1.5 km (`[train] traffic_loco_range_m`). Long-distance trains
  get 7 coaches, the others 4.
- **Operators:** the timetable names each run's railway company (GTFS
  agency); `set_train_for_operator(prefix, id, scale)` gives its runs a
  train, before the kind's. `node_3d.gd`: "DB Regio" (the Hochrhein line's RB
  30 and RE 3) runs as class 641 railcars. A train without coaches is a
  railcar, `[train] traffic_units` of them coupled.
- **Fleets:** `set_train` gives the default train (the Re 4/4 with EW IV
  coaches), `set_train_for_kind(kind, id, scale)` another one for a GTFS
  route type. `node_3d.gd` gives the S-Bahn (109) the Re 450 unit. A train
  whose `wagon_model` lists several models is a fixed unit (one coach of
  each); every second run has it turned, the control car ahead.
- **Clock:** Swiss local time. With "use system time" the real one, else the
  time of day of the settings, running on. Outside the feed's year the same
  weekday inside it is used.
- **Limits:** a train appears at its first stop on the bake and disappears at
  its last; legs whose real way is not baked are left out (the list is
  printed by the bake); scheduled trains do not see each other or the driven
  train; the Re 4/4 with EW IV coaches stands in for every train that is
  not an S-Bahn, and every S-Bahn is one 100 m Re 450 unit.
- **Probe:** `provpilot/tests/probe_rail_traffic.tscn`.
