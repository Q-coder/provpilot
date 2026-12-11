extends Node
## Airborne, the wheels hang at full strut extension and hold still on the
## airframe: the strut shifts (src/gear_struts.h) must not follow pitch or
## bank. An airborne start, then stick hard over and back with a pull.
## Run: godot/bin/godot.macos.editor.double.arm64 --headless --path provpilot res://tests/smoke_gear_airborne.tscn [-- <aircraft id>]
const E := 2682767.0
const N := 1258797.0
var _fails: Array[String] = []

func _check(ok: bool, what: String) -> void:
	if ok:
		print("  PASS: " + what)
	else:
		_fails.append(what)
		printerr("  FAIL: " + what)

func _ready() -> void:
	get_window().size = Vector2i(1200, 800)
	var id := "c172p"
	var args := OS.get_cmdline_user_args()
	if args.size() > 0:
		id = args[0]
	var root: Node = (load("res://node_3d.tscn") as PackedScene).instantiate()
	add_child(root)
	await get_tree().create_timer(3.0).timeout
	var s: Dictionary = root._settings.get_settings()
	s["aircraft_%s_start_agl_ft" % id] = 4000.0
	s["aircraft_%s_start_speed_kt" % id] = 110.0
	s["aircraft_%s_start_heading_deg" % id] = 155.0
	s["weather_layers"] = []
	s["live_weather"] = false
	root._push_weather_settings()
	root._on_welcome_flight_requested(id, E, N, 155.0)
	var waited := 0.0
	while not root.terrain_initialized and waited < 60.0:
		await get_tree().create_timer(0.5).timeout
		waited += 0.5
	await get_tree().create_timer(4.0).timeout
	root._cancel_intro_zoom()
	root._welcome_screen.visible = false
	var jsb = root.jsb_node
	_check(jsb != null and jsb.is_initialized() and root._spawn.is_airborne_start(), "%s initialised airborne" % id)
	await get_tree().create_timer(3.0).timeout
	var n: int = root._aircraft.get_strut_shifts().size()
	_check(n > 0, "strut units configured (%d)" % n)
	var lo: Array = []
	var hi: Array = []
	for i in range(n):
		lo.append(INF)
		hi.append(-INF)
	var roll_lo := INF
	var roll_hi := -INF
	var pitch_lo := INF
	var pitch_hi := -INF
	var wow := false
	var t := 0.0
	while t < 12.0:
		# right, left, then a pull and a push
		jsb.set_input_aileron(1.0 if t < 3.0 else (-1.0 if t < 8.0 else 0.0))
		jsb.set_input_elevator(0.0 if t < 8.0 else (-0.6 if t < 10.0 else 0.5))
		await get_tree().process_frame
		t += get_process_delta_time()
		var shifts: PackedFloat64Array = root._aircraft.get_strut_shifts()
		for i in range(n):
			lo[i] = minf(lo[i], shifts[i])
			hi[i] = maxf(hi[i], shifts[i])
		var roll: float = jsb.get_roll_deg()
		var pitch: float = jsb.get_pitch_deg()
		roll_lo = minf(roll_lo, roll)
		roll_hi = maxf(roll_hi, roll)
		pitch_lo = minf(pitch_lo, pitch)
		pitch_hi = maxf(pitch_hi, pitch)
		for c in jsb.get_gear_contacts():
			wow = wow or c["wow"]
	jsb.set_input_aileron(0.0)
	jsb.set_input_elevator(0.0)
	print("  [diag] roll %.0f .. %.0f deg, pitch %.0f .. %.0f deg" % [roll_lo, roll_hi, pitch_lo, pitch_hi])
	_check(not wow, "stayed off the ground")
	_check(roll_hi - roll_lo > 60.0 and pitch_hi - pitch_lo > 15.0, "manoeuvred (roll over %.0f deg, pitch over %.0f deg)" % [roll_hi - roll_lo, pitch_hi - pitch_lo])
	for i in range(n):
		_check(hi[i] - lo[i] < 0.002, "strut %d holds still in the air (shift %.3f .. %.3f m)" % [i, lo[i], hi[i]])
	if _fails.is_empty():
		print("smoke_gear_airborne: OK")
		get_tree().quit(0)
	else:
		printerr("smoke_gear_airborne: %d failure(s): %s" % [_fails.size(), ", ".join(_fails)])
		get_tree().quit(1)
