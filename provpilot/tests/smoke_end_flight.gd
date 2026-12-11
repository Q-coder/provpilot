extends Node
## Smoke: Escape in a flight asks "End flight?" (docs/LOGBOOK.md).
##  - Cancel (or a second Escape) flies on, the flight stays open;
##  - No goes to the menu, the flight stays open and Continue is offered;
##  - Yes closes the logbook entry (To = the airport the aircraft stands on)
##    and goes to the menu with nothing to continue;
##  - a flight closed after the aircraft left the tree (the app quits) ends
##    where it was last sampled, not at 0 N 0 E.
## The logbook goes to a scratch directory below user://.
## Run: godot --headless --path provpilot res://tests/smoke_end_flight.tscn
const E := 2682767.0   # LSZH
const N := 1258797.0
var _fails := 0

func _check(ok: bool, what: String) -> void:
	print(("  PASS: " if ok else "  FAIL: ") + what)
	if not ok:
		_fails += 1

func _key(k: Key, down: bool) -> void:
	var ev := InputEventKey.new()
	ev.keycode = k
	ev.physical_keycode = k
	ev.pressed = down
	Input.parse_input_event(ev)

func _escape() -> void:
	_key(KEY_ESCAPE, true)
	for i in 4:
		await get_tree().process_frame
	_key(KEY_ESCAPE, false)
	for i in 4:
		await get_tree().process_frame

func _fly(root: Node) -> void:
	root._on_welcome_flight_requested("c172p", E, N, 155.0)
	await get_tree().create_timer(1.0).timeout
	root._cancel_intro_zoom()
	var waited := 0.0
	while root._fly_loading and waited < 120.0:
		await get_tree().create_timer(0.5).timeout
		waited += 0.5
	root._welcome_screen.visible = false

func _newest(dir: String) -> Dictionary:
	var all: Array = FlightLog.read_entries(dir)
	return all[0] if all.size() > 0 else {}

func _ready() -> void:
	var dir: String = ProjectSettings.globalize_path("user://smoke_end_flight")
	DirAccess.make_dir_recursive_absolute(dir)
	for f in ["logbook.json"]:
		if FileAccess.file_exists(dir.path_join(f)):
			DirAccess.remove_absolute(dir.path_join(f))
	var root: Node = (load("res://node_3d.tscn") as PackedScene).instantiate()
	add_child(root)
	await get_tree().create_timer(3.0).timeout
	root._flight_log.set_directory(dir)
	await _fly(root)
	await get_tree().create_timer(34.0).timeout   # a flight under 30 s is not an entry
	var jsb = root.jsb_node
	_check(root._flight_log.is_recording(), "the flight is being logged")

	await _escape()
	_check(root._end_dialog_up(), "Escape in a flight: the End flight? dialog")
	_check(not root._welcome_screen.visible, "the menu is not up yet")
	_check(not jsb.is_processing(), "the flight stands still while the question is up")
	await _escape()
	_check(not root._end_dialog_up() and jsb.is_processing(), "a second Escape is Cancel: flying on")
	_check(root._flight_log.is_recording() and not root._welcome_screen.visible, "Cancel: flight open, no menu")

	await _escape()
	root._on_end_flight_cancel()
	_check(not root._end_dialog_up() and jsb.is_processing() and root._flight_log.is_recording(), "Cancel button: flying on")

	await _escape()
	root._on_end_flight_no()
	_check(root._welcome_screen.visible and root._flight_log.is_recording(), "No: the menu, the flight stays open")
	_check(root._can_continue(), "No: Continue is offered")
	_check(_newest(dir).is_empty(), "No: nothing written to the logbook yet")
	root._on_welcome_continue_requested()
	await get_tree().create_timer(1.0).timeout

	await _escape()
	_check(root._end_dialog_up(), "back in the flight, Escape asks again")
	root._on_end_flight_yes()
	_check(root._welcome_screen.visible and not root._flight_log.is_recording(), "Yes: the menu, the flight is closed")
	_check(not root._can_continue(), "Yes: nothing to continue")
	var e: Dictionary = _newest(dir)
	_check(String(e.get("to", "")) == "LSZH" and String(e.get("result", "")) == "Completed", "Yes: logbook entry to %s, %s" % [str(e.get("to", "?")), str(e.get("result", "?"))])
	_check(absf(float(e.get("to_lat", 0.0)) - 47.45) < 0.1, "Yes: end position recorded (%.3f N)" % float(e.get("to_lat", 0.0)))

	# the app quits: the aircraft node is off the tree when the flight is closed
	await _fly(root)
	_check(root._can_continue() or root._flight_log.is_recording(), "a new Fly! starts a new flight")
	await get_tree().create_timer(34.0).timeout
	var ac: Node3D = root._ac
	var parent: Node = ac.get_parent()
	parent.remove_child(ac)
	root._end_logged_flight()
	parent.add_child(ac)
	var q: Dictionary = _newest(dir)
	_check(String(q.get("to", "")) == "LSZH", "closed without the aircraft in the tree: to %s (was 0.000 N 0.000 E)" % str(q.get("to", "?")))

	print("SMOKE RESULT: ", "PASS" if _fails == 0 else "FAIL (%d)" % _fails)
	get_tree().quit(0 if _fails == 0 else 1)
