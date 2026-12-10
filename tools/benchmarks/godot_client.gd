extends SceneTree

const WARMUP := 8
const SAMPLES := 48
const CHUNK_BYTES := 48 * 1024
var game
var wire: StreamPeerTCP
var initial_us: int
var binary := OS.get_environment("CDE2_BENCH_WIRE") != "legacy-json"


func _initialize() -> void:
	run.call_deferred()


func run() -> void:
	var feed := TCPServer.new()
	if feed.listen(0, "127.0.0.1") != OK:
		quit(1)
		return
	game = load("res://encounter.tscn").instantiate()
	root.add_child(game)
	game.set_process(false)
	if game.tcp.connect_to_host("127.0.0.1", feed.get_local_port()) != OK:
		quit(1)
		return
	while not feed.is_connection_available():
		await process_frame
	wire = feed.take_connection()
	wire.set_no_delay(true)
	game._process(0.0)
	feed.stop()
	Engine.max_fps = 0
	var model: Dictionary = JSON.parse_string(FileAccess.get_file_as_string("res://snapshot.json"))
	var opening_packet := catalog_record(model) + update_record(model) if binary else json_line(model)
	model.erase("ship_visuals")
	var packets: Array[PackedByteArray] = []
	var traffic: Dictionary
	for body in model.bodies:
		if body.id == model.traffic:
			traffic = body
	for i in WARMUP + SAMPLES:
		model.time_s = float(i) / 8
		traffic.position[1] -= 0.125
		packets.append(update_record(model) if binary else json_line(model))
	initial_us = deliver(opening_packet)
	if initial_us < 0 or latest_hud().get("fleet_count") != model.fleet_count:
		quit(1)
		return
	for scenario in ["flight", "moon_map", "paused_flight"]:
		var target := 2 if scenario == "moon_map" else 0
		while game.mode != target:
			game.change_view()
		model.paused = true
		var paused := json_line(hud_record(model)) if binary else json_line(model)
		var cpu: Array[int] = []
		var frame: Array[int] = []
		var calls: Array[int] = []
		var measured_bytes := 0
		for i in WARMUP + SAMPLES:
			var bytes := packets[i]
			if scenario == "paused_flight":
				bytes = PackedByteArray() if binary and i > 0 else paused
			var start := Time.get_ticks_usec()
			var cost := deliver(bytes)
			if cost < 0 or latest_hud().time_s != (model.time_s if scenario == "paused_flight" else float(i) / 8):
				quit(1)
				return
			await process_frame
			if i >= WARMUP:
				measured_bytes += bytes.size()
				frame.append(Time.get_ticks_usec() - start)
				cpu.append(cost)
				calls.append(int(Performance.get_monitor(Performance.RENDER_TOTAL_DRAW_CALLS_IN_FRAME)))
		cpu.sort()
		frame.sort()
		calls.sort()
		print("CDE2_GODOT_BENCH ", JSON.stringify({
			"ships": model.fleet_count, "view": scenario, "samples": SAMPLES,
			"wire": "binary" if binary else "legacy-json", "received_bytes": measured_bytes,
			"adapter": RenderingServer.get_video_adapter_name(), "display": DisplayServer.get_name(),
			"first_state_us": initial_us, "apply_us_p50": cpu[SAMPLES / 2],
			"apply_us_p95": cpu[ceili(SAMPLES * 0.95) - 1], "frame_us_p50": frame[SAMPLES / 2],
			"frame_us_p95": frame[ceili(SAMPLES * 0.95) - 1], "draw_calls_p50": calls[SAMPLES / 2],
			"flight_nodes": game.flight.find_children("*", "", true, false).size()
		}))
	wire.disconnect_from_host()
	quit()


func latest_hud() -> Dictionary:
	# Read only timing metadata. Materializing the legacy snapshot would add an
	# artificial full-fleet conversion to each sampled frame on the binary path.
	return game.stream.hud if "stream" in game else game.state


func json_line(value: Dictionary) -> PackedByteArray:
	return (JSON.stringify(value, "", false, true) + "\n").to_utf8_buffer()


func catalog_record(model: Dictionary) -> PackedByteArray:
	var bodies := []
	for body: Dictionary in model.bodies:
		var entry := body.duplicate()
		entry.erase("position")
		bodies.append(entry)
	return json_line({"op": "catalog", "session": model.session, "bodies": bodies, "ship_visuals": model.ship_visuals})


func hud_record(model: Dictionary) -> Dictionary:
	var hud := model.duplicate()
	hud.erase("bodies")
	hud.erase("ship_visuals")
	hud.op = "state"
	return hud


func update_record(model: Dictionary) -> PackedByteArray:
	var positions := PackedByteArray()
	positions.resize(8 + 24 * model.bodies.size())
	positions.encode_u32(0, 0x31503347)  # G3P1
	positions.encode_u32(4, model.bodies.size())
	for i in model.bodies.size():
		var point: Array = model.bodies[i].position
		for axis in 3:
			positions.encode_double(8 + i * 24 + axis * 8, point[axis])
	positions.append_array(json_line(hud_record(model)))
	return positions


# Keep delivery deterministic even when a snapshot spans the TCP receive buffer.
# Time only the production receive/parse/present calls in the CPU column.
func deliver(packet: PackedByteArray) -> int:
	if packet.is_empty():
		var start := Time.get_ticks_usec()
		game._process(0.0)
		return Time.get_ticks_usec() - start
	var elapsed := 0
	for offset in range(0, packet.size(), CHUNK_BYTES):
		var chunk := packet.slice(offset, offset + CHUNK_BYTES)
		if wire.put_data(chunk) != OK:
			return -1
		var deadline := Time.get_ticks_usec() + 2000000
		while game.tcp.get_available_bytes() < chunk.size():
			if game.tcp.poll() != OK or Time.get_ticks_usec() > deadline:
				return -1
			OS.delay_usec(20)
		var start := Time.get_ticks_usec()
		game._process(0.0)
		elapsed += Time.get_ticks_usec() - start
	return elapsed
