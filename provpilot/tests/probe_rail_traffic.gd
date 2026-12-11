extends Node
## Probe: the scheduled trains (RailTraffic, rails/timetable.json). Starts
## the car at PROBE_ICAO (default LSZH) with the clock fixed on PROBE_DAY
## (default 358: Monday 7 December 2026) at PROBE_HOUR (default 8),
## reports how many trains run and are drawn and what a frame of them costs,
## and saves PROBE_PNG looking at the train nearest to the start.

var app: Node = null
var frame := 0
var phase := "boot"
var t := 0.0
var cam: Camera3D = null
var day := 358
var secs := 8.0 * 3600.0


func _ready() -> void:
	if OS.get_environment("PROBE_DAY") != "":
		day = int(OS.get_environment("PROBE_DAY"))
	if OS.get_environment("PROBE_HOUR") != "":
		secs = float(OS.get_environment("PROBE_HOUR")) * 3600.0
	app = load("res://node_3d.tscn").instantiate()
	add_child(app)


func _process(delta: float) -> void:
	frame += 1
	t += delta
	if frame > 60000:
		printerr("PROBE: timeout in ", phase)
		get_tree().quit(1)
		return
	match phase:
		"boot":
			if app._welcome_screen != null and frame > 5:
				var icao := OS.get_environment("PROBE_ICAO") if OS.get_environment("PROBE_ICAO") != "" else "LSZH"
				for a in AirportsLib.load_default():
					if a.get("icao", "") == icao:
						for rwy in a.get("runways", []):
							var parts: PackedStringArray = String(rwy.get("designator", "")).split("/")
							if parts.size() > 0 and rwy.has("threshold_" + parts[0]):
								var th: Dictionary = rwy["threshold_" + parts[0]]
								app._on_welcome_flight_requested("car", th["e"], th["n"], rwy.get("heading_deg", 0.0))
								app._welcome_screen.hide_welcome()
								phase = "wait"
								return
				printerr("PROBE: airport not found")
				get_tree().quit(1)
		"wait":
			if not app._fly_loading and not app._pending_terrain_init and not app._intro_playing and app._drive_mode.is_active():
				phase = "look"
				t = 0.0
		"look":
			if t < 2.0:
				return
			var rt: RailTraffic = app._rail_traffic
			if rt.get_run_count() == 0:
				printerr("PROBE: no timetable loaded")
				get_tree().quit(1)
				return
			var ac: Vector3 = app.get_node("AC").global_position
			# the day's traffic, hour by hour
			var line := ""
			for h in range(0, 24, 2):
				rt.set_clock_override(day, h * 3600.0)
				rt.update(0.0, ac)
				line += "%02d h: %d  " % [h, rt.get_active_count()]
			print("PROBE: trains on their way, ", line)
			# no train jumps: each stays within what 10 s at 160 km/h allow
			var worst := 0.0
			var prev := {}
			for k in 360:
				rt.set_clock_override(day, secs + k * 10.0)
				rt.update(0.0, ac)
				var pos: PackedVector2Array = rt.get_positions()
				var ids: PackedInt32Array = rt.get_ids()
				var now := {}
				for i in ids.size():
					now[ids[i]] = pos[i]
					if prev.has(ids[i]):
						worst = maxf(worst, pos[i].distance_to(prev[ids[i]]))
				prev = now
			print("PROBE: the farthest a train moved in 10 s over an hour: %.0f m (%.0f km/h)" % [worst, worst * 0.36])
			rt.set_clock_override(day, secs)
			var t0 := Time.get_ticks_usec()
			for k in 200:
				rt.update(0.0, ac)
			var us: float = (Time.get_ticks_usec() - t0) / 200.0
			print("PROBE: %d trains in the timetable, %d on their way at %.1f h, %d drawn (%d vehicles) around the start; an update takes %.0f us" % [
				rt.get_run_count(), rt.get_active_count(), secs / 3600.0, rt.get_drawn_trains(), rt.get_drawn_vehicles(), us])
			# the coach nearest to the start
			var best := Transform3D()
			var bd := 1e18
			for c in rt.get_children():
				# PROBE_MODEL: only this train's vehicles (e.g. re450)
				if c is MultiMeshInstance3D and (String(c.name).contains("Coach") or OS.get_environment("PROBE_LOCO") != "") and String(c.name).begins_with(OS.get_environment("PROBE_MODEL")):
					for i in c.multimesh.visible_instance_count:
						var x: Transform3D = c.global_transform * c.multimesh.get_instance_transform(i)
						if x.origin.distance_to(ac) < bd:
							bd = x.origin.distance_to(ac)
							best = x
			print("PROBE: the nearest coach is %.0f m from the start" % bd)
			if bd > 1e17:
				get_tree().quit(1)
				return
			var up: Vector3 = app.get_node("AC").global_transform.basis.y.normalized()
			var fwd: Vector3 = best.basis.z.normalized()
			var side: Vector3 = up.cross(fwd).normalized()
			var dist := float(OS.get_environment("PROBE_DIST")) if OS.get_environment("PROBE_DIST") != "" else 45.0
			cam = Camera3D.new()
			add_child(cam)
			cam.near = 0.5
			cam.far = 30000.0
			cam.fov = 50.0
			var eye: Vector3 = best.origin + side * dist + fwd * dist * 0.9 + up * dist * 0.3
			cam.global_transform = Transform3D(Basis.looking_at(best.origin + fwd * 20.0 - eye, up), eye)
			cam.make_current()
			app._vfr_map.visible = false
			phase = "shot"
			t = 0.0
		"shot":
			cam.make_current()
			if t > 4.0:
				print("PROBE: %.0f fps with the trains in view" % Engine.get_frames_per_second())
				var png := OS.get_environment("PROBE_PNG")
				if png != "":
					get_viewport().get_texture().get_image().save_png(png)
				get_tree().quit(0)
