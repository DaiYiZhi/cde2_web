extends Control

const FlightView = preload("res://flight_view.tscn")
const Navigation = preload("res://navigation.gd")
const EncounterStream = preload("res://encounter_stream.gd")
const MINT = Color("#70efd5")
const AMBER = Color("#ffbb73")
const TEXT = Color("#e5eef5")
const MUTED = Color("#9aafbf")
const PANEL = Color("#112030")
const MODES = ["近距飞行", "地月总览", "月球舰队", "地球舰队"]

var tcp := StreamPeerTCP.new()
var handshake := false
var stream := EncounterStream.new()
var state: Dictionary:
	get:
		return stream.snapshot()
var _session := ""
var _outcome := ""
var _geometry_dirty := false
var _hud_dirty := false
var flight = FlightView.instantiate()
var nav := Navigation.new()
var scene_view := SubViewportContainer.new()
var flight_viewport := SubViewport.new()
var mode := 0
var clock_label: Label
var range_label: Label
var fuel_label: Label
var fleet_label: Label
var mission: Label
var preview_label: Label
var event_label: Label
var view_label: Label
var pause_button: Button
var speed_button: Button
var confirm_button: Button
var cancel_button: Button
var directions := HBoxContainer.new()
var planning := VBoxContainer.new()
var range_title: Label
var error_text := ""


func box(color: Color, margin: int = 0) -> StyleBoxFlat:
	var result := StyleBoxFlat.new()
	result.bg_color = color
	for side in [SIDE_LEFT, SIDE_TOP, SIDE_RIGHT, SIDE_BOTTOM]:
		result.set_content_margin(side, margin)
	return result


func surface(parent: Control, color: Color, margin: int) -> PanelContainer:
	var panel := PanelContainer.new()
	panel.add_theme_stylebox_override("panel", box(color, margin))
	parent.add_child(panel)
	return panel


func label(parent: Control, value: String, font_size: int, tint: Color = TEXT, wrap: bool = false) -> Label:
	var item := Label.new()
	item.text = value
	item.add_theme_font_size_override("font_size", font_size)
	item.add_theme_color_override("font_color", tint)
	if wrap:
		item.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	parent.add_child(item)
	return item


func button(parent: Control, value: String, callback: Callable, primary: bool = false) -> Button:
	var item := Button.new()
	item.text = value
	item.focus_mode = Control.FOCUS_NONE
	item.mouse_default_cursor_shape = Control.CURSOR_POINTING_HAND
	item.custom_minimum_size.y = 36
	item.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	item.add_theme_font_size_override("font_size", 15)
	for status in ["normal", "hover", "pressed", "disabled"]:
		var color := Color("#243849")
		if primary:
			color = Color("#20564f")
		if status == "hover" or status == "pressed":
			color = color.lightened(0.12)
		if status == "disabled":
			color = Color("#1a2a38")
		item.add_theme_stylebox_override(status, box(color, 5))
	item.pressed.connect(callback)
	parent.add_child(item)
	return item


func line(parent: Control) -> void:
	var rule := ColorRect.new()
	rule.color = Color("#314354")
	rule.custom_minimum_size.y = 1
	parent.add_child(rule)


func _ready() -> void:
	stream.published.connect(_published)
	stream.server_error.connect(_server_error)
	var family := SystemFont.new()
	family.font_names = PackedStringArray(["Noto Sans CJK SC", "Microsoft YaHei", "DejaVu Sans"])
	theme = Theme.new()
	theme.default_font = family
	get_window().min_size = Vector2i(920, 650)
	ui()
	var args := OS.get_cmdline_user_args()
	if args.size() != 1 or tcp.connect_to_host("127.0.0.1", args[0].to_int()) != OK:
		error_text = "请通过 Operator 的「启动 Godot 游戏」连接仿真。"
		mission.text = error_text


func ui() -> void:
	var frame := VBoxContainer.new()
	frame.add_theme_constant_override("separation", 0)
	add_child(frame)
	frame.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	var header := HBoxContainer.new()
	surface(frame, Color("#0d1a28"), 15).add_child(header)
	label(header, "C D E 2", 21, MINT)
	label(header, "     /     地月交会", 23)
	var spacer := Control.new()
	spacer.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	header.add_child(spacer)
	clock_label = label(header, "T + 00:00.0", 21)
	line(frame)
	var body := HBoxContainer.new()
	body.size_flags_vertical = Control.SIZE_EXPAND_FILL
	body.add_theme_constant_override("separation", 0)
	frame.add_child(body)
	var field := Control.new()
	field.clip_contents = true
	field.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	body.add_child(field)
	scene_view.stretch = true
	field.add_child(scene_view)
	scene_view.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	flight_viewport.own_world_3d = true
	scene_view.add_child(flight_viewport)
	flight_viewport.add_child(flight)
	field.add_child(nav)
	nav.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	nav.flight = flight
	flight.camera_changed.connect(redraw_flight)
	flight_viewport.size_changed.connect(redraw_flight)
	scene_view.visibility_changed.connect(redraw_flight, CONNECT_DEFERRED)
	view_label = label(field, "", 15, TEXT)
	view_label.position = Vector2(19, 15)
	view_label.mouse_filter = Control.MOUSE_FILTER_IGNORE
	var side := surface(body, PANEL, 18)
	side.custom_minimum_size.x = 315
	var scroll := ScrollContainer.new()
	scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	side.add_child(scroll)
	var column := VBoxContainer.new()
	column.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	column.add_theme_constant_override("separation", 9)
	scroll.add_child(column)
	label(column, "月轨飞行席  /  01", 15, MINT)
	label(column, "隼  →  雨燕", 30)
	mission = label(column, "正在连接地月仿真…", 16, TEXT, true)
	event_label = label(column, "", 14, AMBER, true)
	event_label.visible = false
	line(column)
	range_title = label(column, "两船中心距离", 14, MUTED)
	range_label = label(column, "— m", 37)
	fuel_label = label(column, "推进剂   —", 16)
	fleet_label = label(column, "在轨飞船   —", 16)
	line(column)
	column.add_child(planning)
	planning.add_theme_constant_override("separation", 9)
	label(planning, "轨道法向点火", 19)
	preview_label = label(planning, "先选择方向，查看预计净空。", 14, MUTED, true)
	planning.add_child(directions)
	button(directions, "A   负法向", func(): transmit("preview", {"side": -1}))
	button(directions, "D   正法向", func(): transmit("preview", {"side": 1}))
	var decisions := HBoxContainer.new()
	planning.add_child(decisions)
	confirm_button = button(decisions, "确认点火  ↵", confirm, true)
	cancel_button = button(decisions, "取消预览", func(): transmit("cancel"))
	line(planning)
	var timing := HBoxContainer.new()
	column.add_child(timing)
	pause_button = button(timing, "开始飞行", func(): transmit("pause"), true)
	speed_button = button(timing, "1×", func(): transmit("speed"))
	var views := HBoxContainer.new()
	column.add_child(views)
	button(views, "M   切换视图", change_view)
	button(views, "R   重开", func(): transmit("reset"))
	label(surface(frame, Color("#0d1a28"), 9),
			"  空格  开始 / 暂停       A / D  预览       Enter  点火       M  导航       拖动  环绕       滚轮  缩放", 14, MUTED)
	present_view()
	refresh()


func transmit(op: String, fields: Dictionary = {}) -> void:
	if stream.hud.is_empty() or tcp.get_status() != StreamPeerTCP.STATUS_CONNECTED:
		return
	if op == "preview" and stream.hud.distance == null:
		return
	if error_text != "":
		error_text = ""
		refresh()
	var message := fields.duplicate()
	message["op"] = op
	message["session"] = stream.hud.session
	tcp.put_data((JSON.stringify(message) + "\n").to_utf8_buffer())


func confirm() -> void:
	var plan = stream.hud.get("preview")
	if plan is Dictionary and plan.get("status") == "ready":
		transmit("confirm", {"token": plan.token})


func change_view() -> void:
	mode = (mode + 1) % MODES.size()
	present_view()


func redraw_flight() -> void:
	if mode == 0 and scene_view.is_visible_in_tree():
		flight_viewport.render_target_update_mode = SubViewport.UPDATE_ONCE
		nav.queue_redraw()


func present_view() -> void:
	if nav.mode != mode:
		nav.dragging = false
	nav.mode = mode
	nav.state = stream.hud
	nav.positions = stream.positions
	scene_view.visible = mode == 0
	view_label.text = "◈  " + MODES[mode]
	if mode == 0 and not stream.hud.is_empty():
		flight.update_world(stream.hud, stream.positions)
	elif mode == 0:
		redraw_flight()
	else:
		flight_viewport.render_target_update_mode = SubViewport.UPDATE_DISABLED
		nav.queue_redraw()


func _unhandled_key_input(event: InputEvent) -> void:
	if not event is InputEventKey or not event.pressed or event.echo:
		return
	match event.keycode:
		KEY_SPACE: transmit("pause")
		KEY_A: transmit("preview", {"side": -1})
		KEY_D: transmit("preview", {"side": 1})
		KEY_ENTER, KEY_KP_ENTER: confirm()
		KEY_ESCAPE: transmit("cancel")
		KEY_M: change_view()
		KEY_R: transmit("reset")
		KEY_4: transmit("speed")


func _process(_delta: float) -> void:
	tcp.poll()
	if tcp.get_status() != StreamPeerTCP.STATUS_CONNECTED:
		if handshake:
			mission.text = "与地月仿真的连接已断开。请从 Operator 重新启动。"
			set_process(false)
		return
	if not handshake:
		tcp.put_data((OS.get_environment("CDE2_GAME_KEY") + "\n").to_utf8_buffer())
		handshake = true
	var available := tcp.get_available_bytes()
	if available == 0:
		return
	var received := tcp.get_data(available)
	if received[0] != OK:
		tcp.disconnect_from_host()
		return
	receive_bytes(received[1])


func receive_bytes(bytes: PackedByteArray) -> void:
	stream.consume(bytes)
	if _geometry_dirty:
		present_view()
		_geometry_dirty = false
	if _hud_dirty:
		refresh()
		_hud_dirty = false
	if not stream.failure.is_empty():
		tcp.disconnect_from_host()
		mission.text = "仿真数据错误：%s。请从 Operator 重新启动。" % stream.failure
		set_process(false)


func _published(geometry_changed: bool, visuals: Variant) -> void:
	var hud := stream.hud
	var new_session: bool = hud.session != _session
	if new_session:
		mode = 0
		error_text = ""
		_geometry_dirty = true
	elif hud.outcome == "contact" and _outcome != "contact" and mode == 0:
		mode = 2
		_geometry_dirty = true
	if new_session or visuals is Dictionary:
		flight.fleet.configure(visuals if visuals is Dictionary else {})
	nav.state = hud
	_session = hud.session
	_outcome = hud.outcome
	_geometry_dirty = _geometry_dirty or geometry_changed
	_hud_dirty = true


func _server_error(message: String) -> void:
	error_text = message
	_hud_dirty = true


func refresh() -> void:
	var hud := stream.hud
	var plan = hud.get("preview")
	confirm_button.disabled = not (plan is Dictionary and plan.get("status") == "ready")
	cancel_button.disabled = not plan is Dictionary
	if hud.is_empty():
		return
	var seconds := float(hud.time_s)
	clock_label.text = "T + %02d:%04.1f" % [int(seconds / 60), fmod(seconds, 60)]
	range_label.text = "%.1f m" % hud.distance if hud.distance != null else "—"
	range_title.visible = hud.distance != null
	range_label.visible = range_title.visible
	planning.visible = range_title.visible
	var fuel_text := "推进剂     %.3f kg" % hud.fuel if hud.fuel != null else "隼已移除"
	if hud.get("remaining_delta_v_m_s") != null:
		fuel_text += "   ·   Δv %.1f m/s" % hud.remaining_delta_v_m_s
	fuel_label.text = fuel_text
	fleet_label.text = "在轨飞船     %d 艘" % int(hud.fleet_count)
	pause_button.text = "开始飞行   ␣" if hud.paused else "暂停飞行   ␣"
	speed_button.text = "%d×   倍速" % int(hud.speed)
	match hud.outcome:
		"approach": mission.text = "月轨交会在即。提前改变轨道，避开迎近的雨燕。"
		"clear": mission.text = "交会完成。隼已安全飞越雨燕。"
		"contact": mission.text = "交会结束。碰撞双方已移除，其余飞船继续飞行。"
	var preview_text := "选择方向，预览未来 40 秒的最近净空。"
	if plan is Dictionary:
		var direction := "正" if plan.side > 0 else "负"
		match plan.status:
			"pending": preview_text = "正在计算%s法向机动…" % direction
			"failed": preview_text = "预览失败 · %s" % plan.get("error", "")
			"ready":
				preview_text = "%s法向 %.1f m/s  ·  预计净空 %.1f m" % [direction, plan.delta, plan.clearance]
	preview_label.text = preview_text
	var event_text := ""
	if hud.last_burn is Dictionary:
		event_text = "上次点火   %.1f m/s  ·  T+%.1f s" % [hud.last_burn.delta, hud.last_burn.time_s]
	if hud.outcome == "contact":
		for event in hud.events:
			if event.kind == "contact":
				event_text = "碰撞  ·  T+%.2f s\n%s  ×  %s" % [event.time_s, event.bodies[0], event.bodies[1]]
	event_label.text = error_text if error_text != "" else event_text
	event_label.visible = event_label.text != ""
