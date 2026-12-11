extends Node
## Probe: the elevated taxiway edge light fittings (Runways::add_fixtures).
## Starts the car at PROBE_ICAO (default LSZH), reports how many fittings the
## airports got, and saves PROBE_PNG looking at the fitting nearest to the
## start from 2.5 m away.

var app: Node = null
var frame := 0
var phase := "boot"
var t := 0.0
var cam: Camera3D = null


func _ready() -> void:
	app = load("res://node_3d.tscn").instantiate()
	add_child(app)


func _find(n: Node, out: Array) -> void:
	if n is MultiMeshInstance3D and String(n.name).begins_with("TaxiEdgeLights"):
		out.append(n)
	for c in n.get_children():
		_find(c, out)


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
			if t < 1.0:
				return
			var nodes: Array = []
			_find(app, nodes)
			var total := 0
			var best: Vector3 = Vector3.ZERO
			var bd := 1e18
			var ac: Vector3 = app.get_node("AC").global_position
			for n in nodes:
				total += n.multimesh.instance_count
				for i in n.multimesh.instance_count:
					var p: Vector3 = n.global_transform * n.multimesh.get_instance_transform(i).origin
					if p.distance_to(ac) < bd:
						bd = p.distance_to(ac)
						best = p
			print("PROBE: %d fittings in %d cells; the nearest is %.0f m from the start" % [total, nodes.size(), bd])
			if nodes.is_empty():
				get_tree().quit(1)
				return
			var up: Vector3 = app.get_node("AC").global_transform.basis.y.normalized()
			var side: Vector3 = up.cross(Vector3(0, 0, 1)).normalized()
			app.process_mode = Node.PROCESS_MODE_DISABLED     # the camera rig would take the view back
			cam = Camera3D.new()
			add_child(cam)
			cam.near = 0.05
			cam.fov = 40.0
			var eye: Vector3 = best + side * 1.8 + up.cross(side) * 1.4 + up * 1.2
			var target: Vector3 = best + up * 0.18
			cam.global_transform = Transform3D(Basis.looking_at(target - eye, up), eye)
			cam.make_current()
			phase = "shot"
			t = 0.0
		"shot":
			cam.make_current()
			if t > 1.0:
				var png := OS.get_environment("PROBE_PNG")
				if png != "":
					get_viewport().get_texture().get_image().save_png(png)
				get_tree().quit(0)
