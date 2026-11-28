extends Node
## Smoke: a diverged flight model (state not finite or out of any aircraft's
## range) no longer freezes the sim with garbage on the HUD. JSBGodot stops
## stepping and keeps the last good pose; with crash detection off the aircraft
## is set down at the spot on a rebuilt flight model, with it on the crash
## dialog comes up and Resume sets it down.
## Run: godot --headless --path provpilot res://tests/smoke_fdm_divergence.tscn
const E := 2682767.0
const N := 1258797.0
var _fails := 0

func _check(ok: bool, what: String) -> void:
	print(("  PASS: " if ok else "  FAIL: ") + what)
	if not ok:
		_fails += 1

func _settle(root: Node) -> void:
	await get_tree().create_timer(1.0).timeout
	root._cancel_intro_zoom()
	var waited := 0.0
	while root._fly_loading and waited < 120.0:
		await get_tree().create_timer(0.5).timeout
		waited += 0.5
	await get_tree().create_timer(6.0).timeout

func _healthy(root: Node, what: String) -> void:
	var jsb = root.jsb_node
	var kt: float = jsb.get_property("velocities/vg-fps") * 0.5925   # ground speed: the wind alone shows on the airspeed
	var agl: float = jsb.get_property("position/h-agl-ft")
	var n2: float = jsb.get_property("propulsion/engine[0]/n2")
	_check(not jsb.is_diverged(), "%s: flight model stepping again" % what)
	_check(is_finite(kt) and absf(kt) < 3.0 and is_finite(agl) and agl < 30.0, "%s: at rest on the ground (%.1f kt, %.1f ft)" % [what, kt, agl])
	_check(n2 > 40.0, "%s: engines running (N2 %.1f)" % [what, n2])
	var p: Vector3 = root._ac.global_position
	_check(is_finite(p.x) and is_finite(p.y) and is_finite(p.z), "%s: aircraft node position finite" % what)
	var t0: float = jsb.get_property("simulation/sim-time-sec")
	await get_tree().create_timer(1.0).timeout
	_check(jsb.get_property("simulation/sim-time-sec") > t0, "%s: simulation time advances" % what)

func _ready() -> void:
	var root: Node = (load("res://node_3d.tscn") as PackedScene).instantiate()
	add_child(root)
	await get_tree().create_timer(3.0).timeout
	var st: Dictionary = root._settings.get_settings()
	for id in ["a10", "md80"]:
		# detection off: recovered at the spot without a dialog
		st["crash_detection"] = false
		root._on_welcome_flight_requested(id, E, N, 155.0)
		await _settle(root)
		root._welcome_screen.visible = false
		var before: Vector3 = root._ac.global_position
		root.jsb_node.debug_force_divergence()
		await get_tree().create_timer(0.5).timeout
		_check(root._fly_loading or not root.jsb_node.is_diverged(), "%s, detection off: recovery started by itself" % id)
		_check(root._crash_dialog == null or not root._crash_dialog.visible, "%s, detection off: no crash dialog" % id)
		await _settle(root)
		await _healthy(root, "%s recovered" % id)
		_check(root._ac.global_position.distance_to(before) < 50.0, "%s: set down at the spot (%.1f m away)" % [id, root._ac.global_position.distance_to(before)])
		# detection on: crash dialog, Resume sets the aircraft down
		st["crash_detection"] = true
		root.jsb_node.debug_force_divergence()
		await get_tree().create_timer(0.5).timeout
		_check(root._crash_dialog != null and root._crash_dialog.visible and root._crash_reason == "Aircraft destroyed", "%s, detection on: crash dialog (%s)" % [id, root._crash_reason])
		_check(root.jsb_node.is_diverged(), "%s, detection on: flight model held until the pilot decides" % id)
		root._on_crash_resume()
		await _settle(root)
		await _healthy(root, "%s after Resume" % id)
	print("smoke_fdm_divergence: %s" % ("ALL PASS" if _fails == 0 else "%d FAILED" % _fails))
	get_tree().quit(1 if _fails else 0)
