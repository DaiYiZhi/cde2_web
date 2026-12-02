extends Control

const FlightView = preload("res://flight_view.gd")
const Navigation = preload("res://navigation.gd")
const MINT = Color("#70efd5")
const AMBER = Color("#ffbb73")
const TEXT = Color("#e5eef5")
const MUTED = Color("#9aafbf")
const PANEL = Color("#112030")
const MODES = ["近距飞行", "地月总览", "月球舰队", "地球舰队"]

var tcp := StreamPeerTCP.new()
var handshake := false
var buffer := PackedByteArray()
var state: Dictionary = {}
var flight := FlightView.new()
var nav := Navigation.new()
var scene_view := SubViewportContainer.new()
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
	var viewport := SubViewport.new()
	viewport.own_world_3d = true
	scene_view.add_child(viewport)
	viewport.add_child(flight)
	field.add_child(nav)
	nav.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	nav.flight = flight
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
	refresh()


func transmit(op: String, fields: Dictionary = {}) -> void:
	if state.is_empty() or tcp.get_status() != StreamPeerTCP.STATUS_CONNECTED:
		return
	if op == "preview" and state.distance == null:
		return
	error_text = ""
	var message := fields.duplicate()
	message["op"] = op
	message["session"] = state.session
	tcp.put_data((JSON.stringify(message) + "\n").to_utf8_buffer())


func confirm() -> void:
	if not state.is_empty() and state.preview is Dictionary and state.preview.get("status") == "ready":
		transmit("confirm", {"token": state.preview.token})


func change_view() -> void:
	mode = (mode + 1) % MODES.size()
	nav.mode = mode
	scene_view.visible = mode == 0
	refresh()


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
		return
	if not handshake:
		tcp.put_data((OS.get_environment("CDE2_GAME_KEY") + "\n").to_utf8_buffer())
		handshake = true
	var available := tcp.get_available_bytes()
	if available == 0:
		return
	var received := tcp.get_data(available)
	if received[0] != OK:
		return
	buffer.append_array(received[1])
	var cut := buffer.find(10)
	while cut >= 0:
		var packet = JSON.parse_string(buffer.slice(0, cut).get_string_from_utf8())
		buffer = buffer.slice(cut + 1)
		if packet is Dictionary:
			if packet.has("error"):
				error_text = packet.error
			elif packet.has("bodies"):
				if packet.session != state.get("session", ""):
					mode = 0
					error_text = ""
				elif packet.outcome == "contact" and state.get("outcome") != "contact" and mode == 0:
					mode = 2
				nav.mode = mode
				scene_view.visible = mode == 0
				state = packet
		cut = buffer.find(10)
	if not state.is_empty():
		flight.update_world(state)
		nav.state = state
		refresh()


func refresh() -> void:
	nav.queue_redraw()
	view_label.text = "◈  " + MODES[mode]
	confirm_button.disabled = true
	cancel_button.disabled = true
	if state.is_empty():
		return
	var seconds := float(state.time_s)
	clock_label.text = "T + %02d:%04.1f" % [int(seconds / 60), fmod(seconds, 60)]
	range_label.text = "%.1f m" % state.distance if state.distance != null else "—"
	range_title.visible = state.distance != null
	range_label.visible = range_title.visible
	planning.visible = range_title.visible
	fuel_label.text = "推进剂     %.3f kg" % state.fuel if state.fuel != null else "隼已移除"
	fleet_label.text = "在轨飞船     %d 艘" % int(state.fleet_count)
	pause_button.text = "开始飞行   ␣" if state.paused else "暂停飞行   ␣"
	speed_button.text = "%d×   倍速" % int(state.speed)
	match state.outcome:
		"approach": mission.text = "月轨交会在即。提前改变轨道，避开迎近的雨燕。"
		"clear": mission.text = "交会完成。隼已安全飞越雨燕。"
		"contact": mission.text = "交会结束。碰撞双方已移除，其余飞船继续飞行。"
	var plan = state.preview
	preview_label.text = "选择方向，预览未来 40 秒的最近净空。"
	if plan is Dictionary:
		cancel_button.disabled = false
		var direction := "正" if plan.side > 0 else "负"
		match plan.status:
			"pending": preview_label.text = "正在计算%s法向机动…" % direction
			"failed": preview_label.text = "预览失败 · %s" % plan.get("error", "")
			"ready":
				preview_label.text = "%s法向 %.1f m/s  ·  预计净空 %.1f m" % [direction, plan.delta, plan.clearance]
				confirm_button.disabled = false
	event_label.text = ""
	if state.last_burn is Dictionary:
		event_label.text = "上次点火   %.1f m/s  ·  T+%.1f s" % [state.last_burn.delta, state.last_burn.time_s]
	if state.outcome == "contact":
		for event in state.events:
			if event.kind == "contact":
				event_label.text = "碰撞  ·  T+%.2f s\n%s  ×  %s" % [event.time_s, event.bodies[0], event.bodies[1]]
	if error_text != "":
		event_label.text = error_text
	event_label.visible = event_label.text != ""
