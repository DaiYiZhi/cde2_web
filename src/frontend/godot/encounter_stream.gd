extends RefCounted

signal published(geometry_changed: bool, visuals: Variant)
signal server_error(message: String)

# G3P1, read as a little-endian uint32. Its first byte distinguishes a binary
# record from a JSON object, even when the payload contains newlines.
const POSITION_MAGIC := 0x31503347
const HEADER_BYTES := 8
const POSITION_BYTES := 24
const HUD_FIELDS := ["session", "time_s", "paused", "speed", "outcome", "player", "traffic",
		"fleet_count", "distance", "fuel", "events", "preview", "last_burn"]
const BODY_FIELDS := ["id", "name", "radius", "primary"]

var hud: Dictionary = {}
var positions := PackedFloat64Array()
var failure := ""
var _buffer := PackedByteArray()
var _json_scanned := 0
var _catalog: Dictionary = {}
var _catalog_changed := false
var _next_positions := PackedFloat64Array()
var _positions_waiting := false
var _last_legacy := PackedByteArray()
var _snapshot: Dictionary = {}


# Retain the public full-snapshot interface for observers and JSON replay tools.
# Live rendering reads the catalog and packed coordinates directly.
func snapshot() -> Dictionary:
	if _snapshot.is_empty() and not hud.is_empty():
		var bodies := []
		bodies.resize(hud.bodies.size())
		for i in bodies.size():
			var body: Dictionary = hud.bodies[i].duplicate()
			var p := i * 3
			body.position = [positions[p], positions[p + 1], positions[p + 2]]
			bodies[i] = body
		_snapshot = hud.duplicate()
		_snapshot.bodies = bodies
	return _snapshot


func consume(bytes: PackedByteArray) -> void:
	if not failure.is_empty():
		return
	_buffer.append_array(bytes)
	var start := 0
	while start < _buffer.size():
		if _buffer[start] == 0x47:
			if _buffer.size() - start < HEADER_BYTES:
				break
			var count := _buffer.decode_u32(start + 4)
			if _buffer.decode_u32(start) != POSITION_MAGIC or _catalog.is_empty() or count != _catalog.bodies.size() or _positions_waiting:
				failure = "船位数据与目录不一致"
				break
			var end := start + HEADER_BYTES + count * POSITION_BYTES
			if end > _buffer.size():
				break
			_next_positions = _buffer.slice(start + HEADER_BYTES, end).to_float64_array()
			_positions_waiting = true
			start = end
		else:
			var cut := _buffer.find(10, start + _json_scanned)
			if cut < 0:
				_json_scanned = _buffer.size() - start
				break
			_json_scanned = 0
			var line := _buffer.slice(start, cut)
			if line != _last_legacy:
				_control(line)
				if not failure.is_empty():
					break
			start = cut + 1
	if start > 0:
		_buffer = _buffer.slice(start)


func _control(line: PackedByteArray) -> void:
	var packet = JSON.parse_string(line.get_string_from_utf8())
	if not packet is Dictionary:
		failure = "控制消息无效"
		return
	if packet.has("error"):
		server_error.emit(str(packet.error))
		return
	match packet.get("op", ""):
		"catalog":
			if _catalog_changed or _positions_waiting or not packet.get("session") is String or not packet.get("bodies") is Array:
				failure = "飞船目录无效"
				return
			for body in packet.bodies:
				if not body is Dictionary or not body.has_all(BODY_FIELDS):
					failure = "飞船目录条目无效"
					return
			_catalog = packet
			_catalog_changed = true
			_positions_waiting = false
			_next_positions = PackedFloat64Array()
			_last_legacy = PackedByteArray()
		"state":
			if not packet.has_all(HUD_FIELDS) or _catalog.is_empty() or packet.session != _catalog.session or (_catalog_changed and not _positions_waiting):
				failure = "状态消息缺少同一局的目录或船位"
				return
			var geometry_changed := _positions_waiting
			if _positions_waiting:
				positions = _next_positions
				_next_positions = PackedFloat64Array()
				_positions_waiting = false
			var visuals = _catalog.get("ship_visuals") if _catalog_changed else null
			_catalog_changed = false
			packet.erase("op")
			packet.bodies = _catalog.bodies
			_snapshot = {}
			hud = packet
			published.emit(geometry_changed, visuals)
		"":
			if packet.get("bodies") is Array:
				if not packet.has_all(HUD_FIELDS):
					failure = "状态消息缺少飞行数据"
					return
				var xyz := PackedFloat64Array()
				xyz.resize(packet.bodies.size() * 3)
				for i in packet.bodies.size():
					var body = packet.bodies[i]
					if not body is Dictionary or not body.has_all(BODY_FIELDS) or not body.get("position") is Array or body.position.size() != 3:
						failure = "快照船位无效"
						return
					var point: Array = body.position
					for axis in 3:
						xyz[i * 3 + axis] = point[axis]
				_catalog = {}
				_catalog_changed = false
				_positions_waiting = false
				_next_positions = PackedFloat64Array()
				_last_legacy = line
				var visuals = packet.get("ship_visuals") if packet.session != hud.get("session") else null
				hud = packet
				positions = xyz
				_snapshot = packet
				published.emit(true, visuals)
