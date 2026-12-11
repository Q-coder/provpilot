## Probe: put the car on the tunnel floor nearest to PROBE_E / PROBE_N (LV95),
## heading PROBE_HDG, and save the chase view to PROBE_PNG. Prints the floor
## height found. Run with a scratch PWD (docs/ROAD_KIT.md).
extends Node
var app: Node
var flown := false
var t0 := 0
var stage := 0
func _ready() -> void:
	app = (load("res://node_3d.tscn") as PackedScene).instantiate()
	add_child(app)
func _floor(e: float, n: float, hint: float) -> float:
	var ll: Vector2 = Geo.lv95_to_wgs84(e, n)
	return app._world.tunnel_floor_at(ll.x, ll.y, hint)
func _process(_d: float) -> void:
	var pe := float(OS.get_environment("PROBE_E"))
	var pn := float(OS.get_environment("PROBE_N"))
	var hdg := float(OS.get_environment("PROBE_HDG"))
	if not flown:
		if app._welcome_screen != null:
			app._on_welcome_flight_requested("car", pe, pn, hdg)
			app._welcome_screen.hide_welcome()
			flown = true
			t0 = Time.get_ticks_msec()
		return
	var dm = app._drive_mode
	if stage == 0:
		var busy: bool = app._fly_loading or app._pending_terrain_init or app._intro_playing or not dm.is_active()
		if Time.get_ticks_msec() - t0 < 20000 or (busy and Time.get_ticks_msec() - t0 < 200000):
			return
		var ll: Vector2 = Geo.lv95_to_wgs84(pe, pn)
		var terr: float = app._world.scenery_elevation_geodetic(ll.x, ll.y)
		var best := NAN
		var be := pe
		var bn := pn
		for r in range(0, 31, 3):
			for a in range(0, 360, 30):
				var e := pe + r * sin(deg_to_rad(a))
				var n := pn + r * cos(deg_to_rad(a))
				var h := terr - 150.0
				while h < terr + 20.0 and is_nan(best):
					best = _floor(e, n, h)
					h += 1.5
				if not is_nan(best):
					be = e
					bn = n
					break
			if not is_nan(best):
				break
		print("PROBE floor=%.1f terrain=%.1f at %.0f %.0f" % [best, terr, be, bn])
		if is_nan(best):
			get_tree().quit(1)
			return
		app._ac.global_transform = WorldScenery.ac_transform_at(be, bn, best, hdg, app._ac.scale)
		dm.capture_pose()
		dm.set_heading_deg(hdg)
		dm.apply_pose()
		if app.camera_mode != 2:
			app.flip_camera()
		stage = 1
		t0 = Time.get_ticks_msec()
		return
	if stage == 1 and Time.get_ticks_msec() - t0 > 6000:
		get_viewport().get_texture().get_image().save_png(OS.get_environment("PROBE_PNG"))
		get_tree().quit(0)
