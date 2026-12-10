extends SceneTree

var game
var failed := false
var camera_updates := 0


func _initialize() -> void:
	run.call_deferred()


func check(ok: bool, message: String) -> void:
	if not ok:
		push_error(message)
		failed = true


func until(predicate: Callable, message: String) -> bool:
	var deadline := Time.get_ticks_msec() + 15000
	while not predicate.call():
		if Time.get_ticks_msec() > deadline:
			check(false, message)
			quit(1)
			return false
		await process_frame
	return true


func press(key: Key) -> void:
	var event := InputEventKey.new()
	event.keycode = key
	event.pressed = true
	game._unhandled_key_input(event)


func run() -> void:
	game = load("res://encounter.tscn").instantiate()
	root.add_child(game)
	if not await until(func(): return not game.state.is_empty(), "no initial snapshot"):
		return
	var opening: Dictionary = game.state.duplicate(true)
	check(visible_ships() == 2, "only the two nearby ships are drawn")
	var fleet = game.flight.fleet
	var expected := {}
	for id in [opening.player, opening.traffic]:
		var path: String = fleet.by_body[id].model
		expected[path] = true
		check(fleet.batches[path].multimesh.mesh.resource_path == path, "visible ship uses its configured resource")
	check(fleet.batches.size() == expected.size(), "distant models allocated a batch")
	check(opening.remaining_delta_v_m_s > 0 and game.fuel_label.text.contains("Δv"), "live remaining delta-v")
	check(game.flight.markers[opening.traffic].is_equal_approx(Vector3(220,5,0)), "inertial to local axes")
	for count in [10, 6, 4]:
		press(KEY_M)
		if not await until(func(): return game.nav.dots.visible_instance_count == count, "map roster"):
			return
	press(KEY_M)
	press(KEY_D)
	if not await until(func(): return not game.confirm_button.disabled, "preview never became confirmable"):
		return
	check(game.state.time_s == 0 and game.state.fuel == 100, "isolated preview while paused")
	press(KEY_ENTER)
	if not await until(func(): return game.state.last_burn is Dictionary, "confirmation did not execute"):
		return
	check(game.state.fuel < 100 and game.confirm_button.disabled, "consumed preview token and fuel")
	press(KEY_R)
	if not await until(func(): return game.state.session != opening.session, "encounter did not reset"):
		return
	check(game.state.fuel == 100 and game.state.last_burn == null, "fresh session")
	press(KEY_4)
	press(KEY_SPACE)
	if not await until(func(): return game.state.outcome == "contact", "live Jolt contact never arrived"):
		return
	check(game.mode == 2 and game.state.fleet_count == 8 and not game.planning.visible, "contact view and roster")
	check(game.event_label.text.contains(opening.traffic), "contact event lost")
	press(KEY_M)
	press(KEY_M)
	check(game.mode == 0 and game.flight.markers.is_empty(), "removed ships survived a view change")
	check(visible_ships() > 0, "surviving fleet missing after both marked ships were removed")
	game.set_process(false)
	verify_framing(opening)
	verify_configurable_models(opening)
	verify_binary_framing(opening)
	if not failed:
		print("CDE2_GODOT_CLIENT_OK")
	quit(1 if failed else 0)


func packet(snapshot: Dictionary) -> PackedByteArray:
	return (JSON.stringify(snapshot, "", false, true) + "\n").to_utf8_buffer()


func visible_ships() -> int:
	var count := 0
	for batch in game.flight.fleet.batches.values():
		count += batch.multimesh.visible_instance_count
	return count


func verify_framing(opening: Dictionary) -> void:
	game.flight.camera_changed.connect(func(): camera_updates += 1)
	opening.session = "fragmented"
	var player: Dictionary
	var traffic: Dictionary
	for body in opening.bodies:
		if body.id == opening.player:
			player = body
		if body.id == opening.traffic:
			traffic = body
	traffic.position = [player.position[0] + 0.25, player.position[1], player.position[2]]
	var line := packet(opening)
	var split := line.find("隼".to_utf8_buffer()[0]) + 1
	game.receive_bytes(line.slice(0, split))
	check(camera_updates == 0 and game.state.outcome == "contact", "partial snapshot changed the view")
	game.receive_bytes(line.slice(split) + line)
	check(camera_updates == 1 and game.mode == 0, "duplicate snapshot was presented")
	check(game.flight.markers[opening.traffic] == Vector3(0,0,0.25), "lost sub-meter separation at lunar distance")
	game.receive_bytes(packet({"error": "测试错误"}) + line)
	check(camera_updates == 1 and game.event_label.text == "测试错误", "error next to duplicate snapshot")
	game.flight.rotate_view(Vector2(4, 3))
	check(camera_updates == 2 and game.flight_viewport.render_target_update_mode == SubViewport.UPDATE_ONCE,
			"paused camera redraw")
	press(KEY_M)
	check(game.flight_viewport.render_target_update_mode == SubViewport.UPDATE_DISABLED, "hidden 3D viewport")
	traffic.position[0] = player.position[0] + 850.0
	game.receive_bytes(packet(opening))
	check(camera_updates == 2, "hidden flight geometry updated")
	for i in 3:
		press(KEY_M)
	check(not game.flight.markers.has(opening.traffic) and visible_ships() == 1,
			"re-entry used stale geometry or included the 850 m boundary")
	opening.session = "new-session"
	game.receive_bytes(packet({"error": "old"}) + packet(opening) + packet({"error": "new"}))
	check(game.event_label.text == "new" and game.mode == 0, "mixed packet order across reset")
	var occupied := {}
	check(game.nav.reserve_label(Vector2(87, 40), "隼", occupied, true), "priority label")
	check(not game.nav.reserve_label(Vector2(91, 41), "附近的船", occupied, false),
			"overlapping names on opposite sides of a screen cell")
	check(game.nav.reserve_label(Vector2(310, 80), "远船", occupied, false), "distant label")


func verify_configurable_models(opening: Dictionary) -> void:
	var fleet = game.flight.fleet
	var path: String = fleet.fallback_mesh.resource_path
	var bindings := {}
	bindings[opening.traffic] = "other-paint"
	opening.ship_visuals = {
		"default": "cargo", "bindings": bindings,
		"types": {"cargo": {"model": path, "map_color": "#3377aa"},
				"other-paint": {"model": path, "map_color": "#cc5511"}}
	}
	var origin: Array
	for body in opening.bodies:
		if body.id == opening.player:
			origin = body.position
	for body in opening.bodies:
		if body.id == opening.traffic:
			body.position = [origin[0], origin[1] + 12, origin[2]]
	opening.session = "two-types-one-mesh"
	game.receive_bytes(packet(opening))
	check(fleet.batches.size() == 1 and visible_ships() == 2, "shared model must use one batch after rebinding")
	check(fleet.batches[path].multimesh.mesh == fleet.fallback_mesh, "both roles can use the same configured hull")
	check(fleet.marker_color(opening.player) == Color("#3377aa")
			and fleet.marker_color(opening.traffic) == Color("#cc5511"), "per-type map colors and default binding")
	var original_batch = fleet.batches[path]
	opening.erase("ship_visuals")
	opening.time_s += 0.125
	game.receive_bytes(packet(opening))
	check(fleet.batches[path] == original_batch and visible_ships() == 2, "ordinary snapshots keep the binding")


func verify_binary_framing(opening: Dictionary) -> void:
	# Force an LF byte inside a binary64 coordinate; it cannot delimit a record.
	var numeric := PackedByteArray()
	numeric.resize(8)
	numeric.encode_double(0, 3.8e8)
	numeric[0] = 10
	var x := numeric.decode_double(0)
	var bodies: Array = opening.bodies
	var catalog_bodies := []
	var positions := PackedByteArray()
	positions.resize(8 + bodies.size() * 24)
	positions.encode_u32(0, 0x31503347)  # G3P1 in little-endian order
	positions.encode_u32(4, bodies.size())
	for i in bodies.size():
		var body: Dictionary = bodies[i]
		var meta := body.duplicate()
		meta.erase("position")
		catalog_bodies.append(meta)
		var point: Array = body.position
		if body.id == opening.player or body.id == opening.traffic:
			point = [x + (0.25 if body.id == opening.traffic else 0.0), 0.0, 0.0]
		for axis in 3:
			positions.encode_double(8 + i * 24 + axis * 8, point[axis])
	var new_session := "split-位置"
	var directory := packet({"op": "catalog", "session": new_session, "bodies": catalog_bodies})
	var hud := opening.duplicate()
	hud.erase("bodies")
	hud.erase("ship_visuals")
	hud.op = "state"
	hud.session = new_session
	var state_line := packet(hud)
	var original_session: String = game.state.session
	var original_updates := camera_updates
	var utf8_split := directory.find("位".to_utf8_buffer()[0]) + 1
	var lf := positions.find(10, 8)
	check(utf8_split > 0 and lf >= 8, "test frame split points exist")
	game.receive_bytes(directory.slice(0, utf8_split))
	game.receive_bytes(directory.slice(utf8_split) + positions.slice(0, 2))
	game.receive_bytes(positions.slice(2, 7))
	game.receive_bytes(positions.slice(7, lf + 1))
	game.receive_bytes(positions.slice(lf + 1) + state_line.slice(0, -1))
	check(game.state.session == original_session and camera_updates == original_updates,
			"partial mixed update changed the displayed session")
	game.receive_bytes(state_line.slice(-1) + packet({"error": "紧随位置的错误"}))
	check(game.state.session == new_session and camera_updates == original_updates + 1,
			"complete catalog, positions and HUD should present once")
	check(game.flight.markers[hud.traffic] == Vector3(0,0,0.25), "binary position lost sub-metre precision")
	check(game.event_label.text == "紧随位置的错误", "error following binary frame was lost")

	hud.speed = 4
	game.receive_bytes(packet(hud))
	check(game.state.speed == 4 and game.speed_button.text.contains("4"), "HUD-only update not shown")
	check(camera_updates == original_updates + 1, "HUD-only update redrew the 3D world")

	# The next position batch must match the accepted roster.
	positions.encode_u32(4, bodies.size() - 1)
	game.receive_bytes(positions + packet(hud))
	check(game.tcp.get_status() != StreamPeerTCP.STATUS_CONNECTED, "invalid position count was accepted")
	check(camera_updates == original_updates + 1, "invalid frame changed the displayed geometry")
