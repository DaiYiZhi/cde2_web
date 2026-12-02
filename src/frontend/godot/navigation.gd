extends Control

const MINT = Color("#70efd5")
const AMBER = Color("#ffbb73")
const SILVER = Color("#dce6ee")
const FAINT = Color("#7891a9")
const GRID = Color("#243749")
var flight
var state: Dictionary = {}
var mode := 0
var dragging := false


func _gui_input(event: InputEvent) -> void:
	if mode != 0 or not flight:
		return
	if event is InputEventMouseButton:
		if event.button_index == MOUSE_BUTTON_LEFT:
			dragging = event.pressed
		if event.pressed and event.button_index == MOUSE_BUTTON_WHEEL_UP:
			flight.magnify(0.85)
		if event.pressed and event.button_index == MOUSE_BUTTON_WHEEL_DOWN:
			flight.magnify(1.18)
	if event is InputEventMouseMotion and dragging:
		flight.rotate_view(event.relative)
	queue_redraw()


func caption(at: Vector2, value: String, color: Color, font_size: int = 14) -> void:
	draw_string(get_theme_default_font(), at, value, HORIZONTAL_ALIGNMENT_LEFT, -1, font_size, color)


func _draw() -> void:
	if state.is_empty() or not flight or size.x < 2:
		return
	if mode == 0:
		for entry in [[state.player, MINT, "隼"], [state.traffic, AMBER, "雨燕"]]:
			if not flight.ships.has(entry[0]):
				continue
			var model: Node3D = flight.ships[entry[0]]
			if not model.visible or flight.camera.is_position_behind(model.position):
				continue
			var pos: Vector2 = flight.camera.unproject_position(model.position)
			if not Rect2(Vector2(12,12), size - Vector2(86,40)).has_point(pos):
				continue
			var side := 1 if entry[0] == state.player else -1
			var marker := pos + Vector2(21, -24*side)
			draw_line(pos + Vector2(7,-7*side), marker, entry[1], 1, true)
			draw_line(marker, marker + Vector2(12,0), entry[1], 1, true)
			caption(marker + Vector2(16,5), entry[2], entry[1])
		return
	draw_rect(Rect2(Vector2.ZERO, size), Color("#0b1826"))
	for i in range(0, int(size.x), 48):
		draw_line(Vector2(i,0), Vector2(i,size.y), GRID)
	for j in range(0, int(size.y), 48):
		draw_line(Vector2(0,j), Vector2(size.x,j), GRID)
	var indexed := {}
	for body in state.bodies:
		indexed[body.id] = body
	if mode == 1:
		var earth: Array = indexed.earth.position
		var moon: Array = indexed.moon.position
		var scale_m := size.x * 0.72 / (float(moon[0]) - float(earth[0]))
		var origin := Vector2(size.x * 0.14, size.y * 0.53)
		var lunar := project(moon, earth, origin, scale_m)
		draw_dashed_line(origin, lunar, FAINT, 1, 6, true)
		var counts := {"earth": 0, "moon": 0}
		for body in state.bodies:
			if body.primary != "":
				counts[body.primary] += 1
				draw_circle(project(body.position, earth, origin, scale_m), 2, MINT, true, -1, true)
		planet(origin, 10, "地球  /  %d 艘" % counts.earth, Color("#77afe4"))
		planet(lunar, 6, "月球  /  %d 艘" % counts.moon, SILVER)
		caption((lunar + origin) * 0.5 + Vector2(-48,-12),
				"%.0f km" % ((float(moon[0])-float(earth[0]))/1000), FAINT)
	else:
		var key := "moon" if mode == 2 else "earth"
		var focus: Dictionary = indexed[key]
		var center := size * Vector2(0.5, 0.52)
		var scale_m := minf(size.x, size.y) * 0.37 / (2300000.0 if mode == 2 else 10500000.0)
		var radius := float(focus.radius) * scale_m
		draw_circle(center, radius, Color("#23384a") if mode == 2 else Color("#193c55"), true, -1, true)
		draw_arc(center, radius, 0, TAU, 144, FAINT, 1, true)
		caption(center + Vector2(-14,6), focus.name, SILVER)
		for body in state.bodies:
			if body.primary != key:
				continue
			var mark := project(body.position, focus.position, center, scale_m)
			var tint := MINT if body.id == state.player else AMBER if body.id == state.traffic else SILVER
			draw_circle(mark, 4, tint, true, -1, true)
			var label_pos := mark + Vector2(8, -8 if body.id == state.traffic else 15)
			caption(label_pos, body.name, tint)
		var bar_km := 500 if mode == 2 else 2000
		var at := Vector2(22, size.y - 32)
		draw_line(at, at + Vector2(bar_km*1000.0*scale_m, 0), FAINT, 2)
		caption(at + Vector2(0, -7), "%d km" % bar_km, FAINT, 12)


func project(point: Array, origin: Array, center: Vector2, scale_m: float) -> Vector2:
	return center + Vector2((float(point[0])-float(origin[0]))*scale_m,
			-(float(point[1])-float(origin[1]))*scale_m)


func planet(at: Vector2, radius: float, value: String, color: Color) -> void:
	draw_circle(at, radius, color, true, -1, true)
	draw_arc(at, radius+13, 0, TAU, 48, color, 1, true)
	caption(at + Vector2(-32, 46), value, color, 15)
