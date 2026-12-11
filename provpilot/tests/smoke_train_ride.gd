extends Node
## Smoke test for the train ride in the real main scene (DriveMode's train
## mode, src/drive_mode.cpp; welcome screen station mode): select the
## locomotive, the start button reads "Drive!" and the list shows stations;
## Drive! at Schaffhausen (or the first station), W for 25 s. Checks: the
## train snaps to a track, accelerates, follows the track graph and stands on
## the rails. Needs a scenery area with rails/ (scripts/railnet); without
## one the test passes with a note. TRAIN_PNG saves a picture at the end;
## TRAIN_ID rides another train (default re44).

const MAIN_SCENE := "res://node_3d.tscn"
const TIMEOUT_FRAMES := 60000

var app: Node = null
var frame := 0
var phase := "boot"
var phase_frame := 0
var phase_time := 0.0
var fails: Array[String] = []
var pos0: Vector3 = Vector3.ZERO
var track0 := -1
var tracks_seen := {}
var term_started := false
var hold_v := 0.0
var place_from := "Schaffhausen"   # TRAIN_FROM / TRAIN_TO: other stations (Waldshut, Basel Badischer Bahnhof)
var place_to := "Bülach"
var train_id := "re44"   # TRAIN_ID: another train of the Vehicles frame (re450)


func _ready() -> void:
	Input.set_use_accumulated_input(false)
	if OS.get_environment("TRAIN_ID") != "":
		train_id = OS.get_environment("TRAIN_ID")
	if OS.get_environment("TRAIN_FROM") != "":
		place_from = OS.get_environment("TRAIN_FROM")
	if OS.get_environment("TRAIN_TO") != "":
		place_to = OS.get_environment("TRAIN_TO")
	app = load(MAIN_SCENE).instantiate()
	add_child(app)


func check(cond: bool, msg: String) -> void:
	if cond:
		print("  PASS: ", msg)
	else:
		fails.append(msg)
		printerr("  FAIL: ", msg)


func key(k: int, down: bool) -> void:
	var ev := InputEventKey.new()
	ev.keycode = k
	ev.physical_keycode = k
	ev.pressed = down
	Input.parse_input_event(ev)


func _enter(p: String) -> void:
	phase = p
	phase_frame = frame
	phase_time = 0.0


## Frame times by phase (the intro zoom is "wait"), printed when the phase ends.
var _ft: Array[float] = []
var _ft_phase := ""
var _ft_last := 0


func _frame_stats() -> void:
	var now := Time.get_ticks_usec()
	if phase != _ft_phase:
		if _ft.size() > 10:
			_ft.sort()
			var slow := 0
			for v in _ft:
				if v > 50.0:
					slow += 1
			print("FRAMES %s: %d frames, median %.1f ms, 99%% %.1f ms, worst %.0f ms, %d over 50 ms" % [_ft_phase, _ft.size(), _ft[_ft.size() / 2], _ft[int(_ft.size() * 0.99)], _ft[-1], slow])
		_ft.clear()
		_ft_phase = phase
	elif _ft_last > 0:
		_ft.append((now - _ft_last) / 1000.0)
	_ft_last = now


func _process(delta: float) -> void:
	_frame_stats()
	frame += 1
	phase_time += delta
	if app == null or not is_instance_valid(app):
		fail("main scene died in phase '%s'" % phase)
		return
	if frame > TIMEOUT_FRAMES:
		fail("timeout in phase '%s'" % phase)
		return
	match phase:
		"boot":
			if app._welcome_screen != null and frame > 5:
				var ws = app._welcome_screen
				var files: PackedStringArray = app._rail_files("stations.json")
				if files.is_empty():
					print("SMOKE RESULT: PASS (no scenery area with rails/: nothing to ride)")
					get_tree().quit(0)
					return
				ws.set_station_files(files)
				ws._on_aircraft_selected(0)
				check(ws.fly_button_text() == "Fly!", "an aircraft: the button reads Fly!")
				ws._on_vehicle_selected(0)
				check(ws.fly_button_text() == "Drive!" and not ws.is_train_selected(), "the car: Drive!, airports listed")
				ws._on_vehicle_selected(1)
				check(ws.fly_button_text() == "Drive!" and ws.is_train_selected(), "the locomotive: Drive!, stations listed")
				var doc: Dictionary = JSON.parse_string(FileAccess.get_file_as_string(files[0]))
				var st: Dictionary = doc["stations"][0]
				for s in doc["stations"]:
					if s["name"] == place_from:
						st = s
				ws.select_place(st["name"])
				check(ws.select_target(place_to) and ws.get_target_tracks().size() > 0, "the destination picker offers %s (%d tracks)" % [place_to, ws.get_target_tracks().size()])
				var dep: Dictionary = ws.get_departure()
				check(not dep.is_empty() and absf(dep["swiss_e"] - st["tracks"][0]["e"]) < 0.1, "the departure is the station's first track")
				print("SMOKE: train at %s track %s" % [st["name"], st["tracks"][0]["label"]])
				app._on_welcome_flight_requested(train_id, dep["swiss_e"], dep["swiss_n"], dep["heading_deg"])
				ws.hide_welcome()
				check(app._drive_mode.is_armed() and app._drive_mode.is_train(), "Drive! with the locomotive arms the train")
				_enter("wait")
		"wait":
			if not app._fly_loading and not app._pending_terrain_init and not app._intro_playing and app._drive_mode.is_active():
				_enter("settle")
		"settle":
			if frame - phase_frame >= 30:
				track0 = app._drive_mode.get_rail_track()
				check(track0 >= 0, "the train stands on track %d" % track0)
				pos0 = app.get_node("AC").global_position
				key(KEY_W, true)
				_enter("ride")
		"ride":
			tracks_seen[app._drive_mode.get_rail_track()] = true
			if phase_time >= 25.0:
				var moved: float = (app.get_node("AC").global_position - pos0).length()
				var v: float = app._drive_mode.get_speed_kmh()
				check(moved > 150.0 and v > 50.0, "25 s of W: %.0f m at %.0f km/h" % [moved, v])
				check(tracks_seen.size() >= 2, "it ran on into the next track (%d tracks)" % tracks_seen.size())
				var cfg = app._aircraft.get_config()
				var want: int = cfg.get_int("train", "wagons", 0)
				check(app._wagons.size() == want, "the train's %d coaches are coupled (%d)" % [want, app._wagons.size()])
				if app._wagons.size() > 0:
					var pitch: float = cfg.get_float("train", "wagon_length_m", 26.4)
					var first: float = cfg.get_float("vehicle", "length_m", 15.4) * 0.5 + pitch * 0.5
					var far: float = first + (want - 1) * pitch
					var gap: float = (app._wagons[0].global_position - app.get_node("AC").global_position).length()
					var last: float = (app._wagons[-1].global_position - app.get_node("AC").global_position).length()
					check(absf(gap - first) < 0.6 and last > far * 0.9 and last < far + 1.0, "the coaches follow on the track (first %.1f m, last %.1f m behind)" % [gap, last])
				check(app._drive_mode.get_route_goal() == place_to, "the switches are set towards %s (%s)" % [place_to, app._drive_mode.get_route_goal()])
				check(app._vfr_map.get_overlay() == "rails" and app._vfr_map.get_overlay_line_count() > 100, "the map is the rail map (%d tracks)" % app._vfr_map.get_overlay_line_count())
				var route: PackedVector2Array = app._drive_mode.get_route_points()
				check(route.size() > 50 and (place_to != "Bülach" or route[route.size() - 1].distance_to(Vector2(2682687, 1264249)) < 400.0), "the route ahead ends at %s (%d points)" % [place_to, route.size()])
				var ac: Node3D = app.get_node("AC")
				var surf: float = app._world.ground_height_below(ac.global_position + ac.global_transform.basis.y.normalized() * 0.5)
				var h: float = W3DCoords.ecef_to_geodetic(ac.global_position).z
				check(absf(h - surf) < 0.6, "it stands on the drawn rails (%.2f m over the surface below)" % (h - surf))
				key(KEY_W, false)
				hold_v = v
				_enter("hold")
		"hold":
			# no key pressed: the train keeps the speed it was given
			if phase_time >= 8.0:
				var v2: float = app._drive_mode.get_speed_kmh()
				check(absf(v2 - hold_v) < 0.5, "8 s with no key: the speed holds (%.1f -> %.1f km/h)" % [hold_v, v2])
				_enter("shot")
		"terminus":
			# Zürich HB, backing towards the buffer stop: the train stops before the end of the track
			if not app._fly_loading and not app._pending_terrain_init and not app._intro_playing and app._drive_mode.is_active():
				if not term_started:
					term_started = true
					phase_time = 0.0
					pos0 = app.get_node("AC").global_position
				key(KEY_S, true)
				var back: float = (app.get_node("AC").global_position - pos0).length()
				if phase_time > 12.0 and app._drive_mode.get_speed_kmh() == 0.0:
					var tail: float = (app._wagons[-1].global_position - pos0).length() if app._wagons.size() > 0 else 0.0
					check(back < 60.0 and tail < 140.0, "backing into the terminus the train stops at the end of the track (after %.0f m, the last coach %.0f m behind the start)" % [back, tail])
					key(KEY_S, false)
					_enter("done")
				elif phase_time > 150.0:
					check(false, "the train did not stop at the end of the track (%.0f m)" % back)
					key(KEY_S, false)
					_enter("done")
		"shot":
			if frame - phase_frame >= 20:
				var png := OS.get_environment("TRAIN_PNG")
				if png != "":
					get_viewport().get_texture().get_image().save_png(png)
				var ws = app._welcome_screen
				if ws.select_place("Zürich Hauptbahnhof") and ws.select_target("Schaffhausen"):
					var dep: Dictionary = ws.get_departure()
					app._on_welcome_flight_requested(train_id, dep["swiss_e"], dep["swiss_n"], dep["heading_deg"])
					_enter("terminus")
				else:
					_enter("done")
		"done":
			if fails.is_empty():
				print("SMOKE RESULT: PASS (train ride checks ok)")
			else:
				printerr("SMOKE RESULT: FAIL (%d failure%s)" % [fails.size(), "s" if fails.size() != 1 else ""])
			get_tree().quit(0 if fails.is_empty() else 1)


func fail(msg: String) -> void:
	fails.append(msg)
	printerr("SMOKE FAIL: ", msg)
	get_tree().quit(1)
