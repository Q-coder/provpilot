extends Node
## Headless smoke test for the Scenery Library table (Settings > Scenery):
## rows in priority order, renumbered 1..N, moved with the row arrows and the
## Move Up / Move Down buttons, enabled through the check cell. Never saves.
##
##   godot --headless --path provpilot res://tests/smoke_scenery_library.tscn

const COL_PRI := 0
const COL_ON := 1
const COL_NAME := 2
const COL_ASSETS := 3

var fails: Array[String] = []


func check(cond: bool, msg: String) -> void:
	if cond:
		print("  PASS: ", msg)
	else:
		fails.append(msg)
		printerr("  FAIL: ", msg)


func _names(table: Tree) -> Array:
	var out := []
	var it := table.get_root().get_first_child()
	while it:
		out.append(it.get_text(COL_NAME))
		it = it.get_next()
	return out


func _click(table: Tree, pos: Vector2) -> void:
	var mv := InputEventMouseMotion.new()
	mv.position = table.get_global_transform() * pos
	mv.global_position = mv.position
	table.get_viewport().push_input(mv)
	await get_tree().process_frame
	for pressed in [true, false]:
		var ev := InputEventMouseButton.new()
		ev.button_index = MOUSE_BUTTON_LEFT
		ev.pressed = pressed
		ev.position = table.get_global_transform() * pos
		ev.global_position = ev.position
		table.get_viewport().push_input(ev)
	await get_tree().process_frame
	await get_tree().process_frame


func _ready() -> void:
	get_window().size = Vector2i(1920, 1080)   # headless starts at 64 x 64: clicks need the table on screen
	var screen := SettingsScreen.new()
	add_child(screen)
	var store: SettingsStore = screen.get_store()
	# An old-style list: discovery order, duplicate and sparse priorities.
	store.set_setting("scenery_areas", [
		{"name": "C", "path": "/nonexistent/c", "enabled": true, "priority": 14},
		{"name": "A", "path": "/tmp", "enabled": true, "priority": 1},
		{"name": "D", "path": "/nonexistent/d", "enabled": false, "priority": 17},
		{"name": "B", "path": "/nonexistent/b", "enabled": true, "priority": 1},
	])
	screen.show_settings()
	var tabs: TabContainer = screen.find_children("*", "TabContainer", true, false)[0]
	for i in tabs.get_tab_count():
		if tabs.get_tab_title(i) == "Scenery":
			tabs.current_tab = i
	await get_tree().process_frame
	await get_tree().process_frame
	var table: Tree = screen.get_scenery_table()
	check(table != null and table.columns == 5, "the library is a 5-column Tree")
	check(_names(table) == ["A", "B", "C", "D"], "rows in priority order, ties in list order (%s)" % str(_names(table)))
	var areas: Array = store.get_scenery_areas()
	check(areas.map(func(a): return int(a["priority"])) == [1, 2, 3, 4], "priorities renumbered 1..4")
	var row_c: TreeItem = table.get_root().get_child(2)
	check(row_c.get_text(COL_PRI) == "3", "priority column shows the rank")
	check(row_c.get_text(COL_ASSETS) == "folder missing", "missing folder marked")
	check(table.get_root().get_child(0).is_button_disabled(COL_PRI, 0), "top row cannot move up")
	check(table.get_root().get_child(3).is_button_disabled(COL_PRI, 1), "bottom row cannot move down")

	# Row arrow: C (row 3) up -> A, C, B, D. The handler is called directly:
	# the Tree hit-tests its buttons against the real mouse position, which a
	# headless run does not have.
	check(table.get_item_area_rect(row_c, COL_PRI, 0).size.x > 0.0, "row has an up arrow")
	screen._on_area_button_clicked(row_c, COL_PRI, 0, MOUSE_BUTTON_LEFT)
	await get_tree().process_frame
	await get_tree().process_frame
	check(_names(table) == ["A", "C", "B", "D"], "up arrow moves the row one place (%s)" % str(_names(table)))
	check(table.get_selected() != null and table.get_selected().get_text(COL_NAME) == "C", "the moved row stays selected")
	areas = store.get_scenery_areas()
	check(str(areas[1]["name"]) == "C" and int(areas[1]["priority"]) == 2, "store follows: C has priority 2")

	# Move Down button on the selected row -> A, B, C, D again.
	screen._on_move_selected_down()
	await get_tree().process_frame
	check(_names(table) == ["A", "B", "C", "D"], "Move Down moves the selected row (%s)" % str(_names(table)))

	# Check cell: enable D.
	var row_d: TreeItem = table.get_root().get_child(3)
	var on_rect: Rect2 = table.get_item_area_rect(row_d, COL_ON)
	await _click(table, on_rect.position + Vector2(14, on_rect.size.y * 0.5))
	areas = store.get_scenery_areas()
	check(bool(areas[3]["enabled"]), "clicking the On cell enables the area")
	check(store.get_enabled_scenery_areas().map(func(a): return str(a["name"])) == ["A", "B", "C", "D"], "enabled areas come out in table order")

	if fails.is_empty():
		print("SMOKE SCENERY LIBRARY: ALL PASS")
	else:
		printerr("SMOKE SCENERY LIBRARY: %d failure(s)" % fails.size())
	get_tree().quit(0 if fails.is_empty() else 1)
