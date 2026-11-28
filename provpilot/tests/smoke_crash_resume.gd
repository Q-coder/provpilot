extends Node
## Smoke: Resume after a crash sets the aircraft down at the scene, upright and
## at rest (it went on tumbling on the contact springs and crashed again and
## again), and a precise ground that turns into the coarse globe height for a
## moment (tile reloading under the aircraft) does not lift the aircraft.
## Run: godot --headless --path provpilot res://tests/smoke_crash_resume.tscn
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
	await get_tree().create_timer(7.0).timeout

func _ready() -> void:
	var root: Node = (load("res://node_3d.tscn") as PackedScene).instantiate()
	add_child(root)
	await get_tree().create_timer(3.0).timeout
	var st: Dictionary = root._settings.get_settings()
	st["crash_detection"] = true
	root._on_welcome_flight_requested("a10", E, N, 155.0)
	await _settle(root)
	root._welcome_screen.visible = false
	var jsb = root.jsb_node
	var ac: Node3D = root._ac

	# the coarse globe answers for a moment, 33 m above the real ground
	var alt0: float = jsb.get_altitude_ft() * 0.3048
	var ground: float = root._world.ground_height_below(ac.global_position)
	for i in 20:
		root._terrain_elevation.update_terrain_elevation(jsb, ground + 33.0, true, false, true)
		await get_tree().process_frame
	await get_tree().create_timer(1.0).timeout
	var alt1: float = jsb.get_altitude_ft() * 0.3048
	_check(absf(alt1 - alt0) < 1.0, "coarse height while tiles stream: aircraft stays on the ground (%.1f -> %.1f m)" % [alt0, alt1])
	_check(root._crash_reason == "", "coarse height: no crash")

	# drop it nose down from 60 m: a crash
	var before: Vector3 = ac.global_position
	var up: Vector3 = before.normalized()
	var xf: Transform3D = ac.global_transform
	xf = xf.rotated(xf.basis.x.normalized(), deg_to_rad(-50.0))
	xf.origin = before + up * 60.0
	ac.global_transform = xf
	jsb.reinitialize_from_pose(xf, 0.0, ground)
	var waited := 0.0
	while root._crash_reason == "" and waited < 20.0:
		await get_tree().create_timer(0.1).timeout
		waited += 0.1
	_check(root._crash_reason != "", "dropped from 60 m: crash dialog (%s)" % root._crash_reason)

	root._on_crash_resume()
	_check(not root._crash_dialog.visible, "Resume: dialog closed")
	await get_tree().create_timer(12.0).timeout
	var kt: float = jsb.get_property("velocities/vg-fps") * 0.5925
	var agl: float = jsb.get_property("position/h-agl-ft")
	var roll: float = rad_to_deg(jsb.get_property("attitude/phi-rad"))
	var pitch: float = rad_to_deg(jsb.get_property("attitude/theta-rad"))
	_check(absf(kt) < 1.0 and agl < 30.0, "after Resume: at rest on the ground (%.2f kt, %.1f ft)" % [kt, agl])
	_check(absf(roll) < 5.0 and absf(pitch) < 10.0, "after Resume: upright (roll %.1f, pitch %.1f)" % [roll, pitch])
	_check(root._crash_reason == "", "after Resume: no further crash")
	_check(ac.global_position.distance_to(before) < 80.0, "after Resume: at the scene (%.1f m from the start)" % ac.global_position.distance_to(before))
	_check(jsb.get_property("gear/gear-cmd-norm") > 0.5, "after Resume: gear down")
	var p0: Vector3 = ac.global_position
	await get_tree().create_timer(10.0).timeout
	_check(ac.global_position.distance_to(p0) < 0.5 and root._crash_reason == "", "10 s later: still at rest, no crash (moved %.2f m)" % ac.global_position.distance_to(p0))
	print("smoke_crash_resume: %s" % ("ALL PASS" if _fails == 0 else "%d FAILED" % _fails))
	get_tree().quit(1 if _fails else 0)
