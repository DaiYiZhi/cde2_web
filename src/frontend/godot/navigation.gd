extends Control

const SILVER = Color("#dce6ee")
const FAINT = Color("#7891a9")
const GRID = Color("#243749")
const LABEL_CELL := Vector2(90, 28)
var flight
var state: Dictionary = {}
var positions := PackedFloat64Array()
var mode := 0
var dragging := false
var dots := MultiMesh.new()
var disc := GradientTexture2D.new()


func _ready() -> void:
	dots.transform_format = MultiMesh.TRANSFORM_2D
	dots.use_colors = true
	dots.mesh = QuadMesh.new()
	var gradient := Gradient.new()
	gradient.offsets = PackedFloat32Array([0.0, 0.80, 1.0])
	gradient.colors = PackedColorArray([Color.WHITE, Color.WHITE, Color(1, 1, 1, 0)])
	disc.gradient = gradient
	disc.fill = GradientTexture2D.FILL_RADIAL
	disc.fill_from = Vector2(0.5, 0.5)
	disc.fill_to = Vector2(1, 0.5)
	disc.width = 32
	disc.height = 32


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


func caption(at: Vector2, value: String, color: Color, font_size: int = 14) -> void:
	draw_string(get_theme_default_font(), at, value, HORIZONTAL_ALIGNMENT_LEFT, -1, font_size, color)


func _draw() -> void:
	if state.is_empty() or not flight or size.x < 2:
		return
	if mode == 0:
		for entry in [[state.player, flight.fleet.marker_color(state.player), "隼"],
				[state.traffic, flight.fleet.marker_color(state.traffic), "雨燕"]]:
			if not flight.markers.has(entry[0]):
				continue
			var point: Vector3 = flight.markers[entry[0]]
			if flight.camera.is_position_behind(point):
				continue
			var pos: Vector2 = flight.camera.unproject_position(point)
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
	var planets := {}
	for i in state.bodies.size():
		var body: Dictionary = state.bodies[i]
		if body.id == "earth" or body.id == "moon":
			planets[body.id] = i
			if planets.size() == 2:
				break
	if planets.size() < 2:
		return
	if mode == 1:
		var earth: int = planets.earth * 3
		var moon: int = planets.moon * 3
		var separation := project(moon, earth, Vector2.ZERO, 1.0)
		var scale_m := minf(size.x * 0.72 / maxf(absf(separation.x), 1),
				size.y * 0.70 / maxf(absf(separation.y), 1))
		var origin := size * Vector2(0.5, 0.53) - separation * scale_m * 0.5
		var lunar := origin + separation * scale_m
		draw_dashed_line(origin, lunar, FAINT, 1, 6, true)
		var counts := draw_fleet(planets.earth, origin, scale_m, true)
		planet(origin, 10, "地球  /  %d 艘" % counts.earth, Color("#77afe4"))
		planet(lunar, 6, "月球  /  %d 艘" % counts.moon, SILVER)
		var distance_m := Vector3(separation.x, separation.y, positions[moon + 2] - positions[earth + 2]).length()
		caption((lunar + origin) * 0.5 + Vector2(-48,-12),
				"%.0f km" % (distance_m / 1000), FAINT)
	else:
		var key := "moon" if mode == 2 else "earth"
		var focus: Dictionary = state.bodies[planets[key]]
		var center := size * Vector2(0.5, 0.52)
		var scale_m := minf(size.x, size.y) * 0.37 / (2300000.0 if mode == 2 else 10500000.0)
		var radius := float(focus.radius) * scale_m
		draw_circle(center, radius, Color("#23384a") if mode == 2 else Color("#193c55"), true, -1, true)
		draw_arc(center, radius, 0, TAU, 144, FAINT, 1, true)
		caption(center + Vector2(-14,6), focus.name, SILVER)
		draw_fleet(planets[key], center, scale_m, false)
		var bar_km := 500 if mode == 2 else 2000
		var at := Vector2(22, size.y - 32)
		draw_line(at, at + Vector2(bar_km*1000.0*scale_m, 0), FAINT, 2)
		caption(at + Vector2(0, -7), "%d km" % bar_km, FAINT, 12)


func draw_fleet(focus_index: int, center: Vector2, scale_m: float, overview: bool) -> Dictionary:
	var focus: Dictionary = state.bodies[focus_index]
	var counts := {"earth": 0, "moon": 0}
	var cells := {}
	var named: Array = []
	var player_mark := Vector2.INF
	var traffic_mark := Vector2.INF
	var dense: bool = state.fleet_count > 32
	var visible_count := 0
	var diameter := 4.0 if overview else 8.0
	var bounds := Rect2(Vector2.ZERO, size).grow(diameter / 2)
	if dots.instance_count < int(state.fleet_count):
		dots.instance_count = nearest_po2(int(state.fleet_count))
	for i in state.bodies.size():
		var body: Dictionary = state.bodies[i]
		if body.primary == "" or (not overview and body.primary != focus.id):
			continue
		counts[body.primary] = counts.get(body.primary, 0) + 1
		var mark := project(i * 3, focus_index * 3, center, scale_m)
		if not bounds.has_point(mark):
			continue
		var player: bool = body.id == state.player
		var traffic: bool = body.id == state.traffic
		var tint: Color = flight.fleet.marker_color(body.id)
		dots.set_instance_transform_2d(visible_count, Transform2D(0, Vector2.ONE * diameter, 0, mark))
		dots.set_instance_color(visible_count, tint)
		visible_count += 1
		if not overview:
			if player:
				player_mark = mark
			if traffic:
				traffic_mark = mark
			var at := mark + Vector2(8, -8 if traffic else 15)
			if player or traffic or not dense:
				named.append([at, body.name, tint])
			else:
				var cell := Vector2i((at / LABEL_CELL).floor())
				if not cells.has(cell):
					cells[cell] = [at, body.name, tint]
	dots.visible_instance_count = visible_count
	if visible_count > 0:
		draw_multimesh(dots, disc)
	if player_mark.is_finite():
		draw_circle(player_mark, 5, flight.fleet.marker_color(state.player), false, 1.5, true)
	if traffic_mark.is_finite():
		draw_circle(traffic_mark, 3, flight.fleet.marker_color(state.traffic), true, -1, true)
	var occupied := {}
	for item in named:
		if dense:
			reserve_label(item[0], item[1], occupied, true)
		caption(item[0], item[1], item[2])
	for item in cells.values():
		if reserve_label(item[0], item[1], occupied, false):
			caption(item[0], item[1], item[2])
	return counts


# Test text extents only for one ordinary candidate per screen cell. Reserve the
# actual footprint so two labels near opposite sides of a cell edge cannot overlap.
func reserve_label(at: Vector2, value: String, occupied: Dictionary, required: bool) -> bool:
	var font := get_theme_default_font()
	var bounds := Rect2(at - Vector2(0, font.get_ascent(14)),
			font.get_string_size(value, HORIZONTAL_ALIGNMENT_LEFT, -1, 14)).grow(2)
	var tile := Vector2(24, 16)
	var first := Vector2i((bounds.position / tile).floor())
	var end := Vector2i((bounds.end / tile).ceil())
	if not required:
		for y in range(first.y, end.y):
			for x in range(first.x, end.x):
				if occupied.has(Vector2i(x, y)):
					return false
	for y in range(first.y, end.y):
		for x in range(first.x, end.x):
			occupied[Vector2i(x, y)] = true
	return true


func project(point: int, origin: int, center: Vector2, scale_m: float) -> Vector2:
	return center + Vector2((positions[point] - positions[origin]) * scale_m,
			-(positions[point + 1] - positions[origin + 1]) * scale_m)


func planet(at: Vector2, radius: float, value: String, color: Color) -> void:
	draw_circle(at, radius, color, true, -1, true)
	draw_arc(at, radius+13, 0, TAU, 48, color, 1, true)
	caption(at + Vector2(-32, 46), value, color, 15)
