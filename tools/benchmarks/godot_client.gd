extends SceneTree

const WARMUP := 8
const SAMPLES := 48
const CHUNK_BYTES := 48 * 1024
var game
var wire: StreamPeerTCP
var initial_us: int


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
	var opening_packet := (JSON.stringify(model, "", false, true) + "\n").to_utf8_buffer()
	model.erase("ship_visuals")
	var packets: Array[PackedByteArray] = []
	var traffic: Dictionary
	for body in model.bodies:
		if body.id == model.traffic:
			traffic = body
	for i in WARMUP + SAMPLES:
		model.time_s = float(i) / 8
		traffic.position[1] -= 0.125
		packets.append((JSON.stringify(model, "", false, true) + "\n").to_utf8_buffer())
	initial_us = deliver(opening_packet)
	if initial_us < 0 or game.state.get("fleet_count") != model.fleet_count:
		quit(1)
		return
	for scenario in ["flight", "moon_map", "paused_flight"]:
		var target := 2 if scenario == "moon_map" else 0
		while game.mode != target:
			game.change_view()
		model.paused = true
		var paused := (JSON.stringify(model, "", false, true) + "\n").to_utf8_buffer()
		var cpu: Array[int] = []
		var frame: Array[int] = []
		var calls: Array[int] = []
		for i in WARMUP + SAMPLES:
			var start := Time.get_ticks_usec()
			var cost := deliver(paused if scenario == "paused_flight" else packets[i])
			if cost < 0 or game.state.time_s != (model.time_s if scenario == "paused_flight" else float(i) / 8):
				quit(1)
				return
			await process_frame
			if i >= WARMUP:
				frame.append(Time.get_ticks_usec() - start)
				cpu.append(cost)
				calls.append(int(Performance.get_monitor(Performance.RENDER_TOTAL_DRAW_CALLS_IN_FRAME)))
		cpu.sort()
		frame.sort()
		calls.sort()
		print("CDE2_GODOT_BENCH ", JSON.stringify({
			"ships": model.fleet_count, "view": scenario, "samples": SAMPLES,
			"adapter": RenderingServer.get_video_adapter_name(), "display": DisplayServer.get_name(),
			"first_state_us": initial_us, "apply_us_p50": cpu[SAMPLES / 2],
			"apply_us_p95": cpu[ceili(SAMPLES * 0.95) - 1], "frame_us_p50": frame[SAMPLES / 2],
			"frame_us_p95": frame[ceili(SAMPLES * 0.95) - 1], "draw_calls_p50": calls[SAMPLES / 2],
			"flight_nodes": game.flight.find_children("*", "", true, false).size()
		}))
	wire.disconnect_from_host()
	quit()


# Keep delivery deterministic even when a snapshot spans the TCP receive buffer.
# Time only the production receive/parse/present calls in the CPU column.
func deliver(packet: PackedByteArray) -> int:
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
