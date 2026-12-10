extends Node3D

signal camera_changed

@export var flight_range_m: float
@export var moon_backdrop_distance: float
@onready var fleet = $Fleet
@onready var moon: MeshInstance3D = $Moon
@onready var camera: Camera3D = $Camera

var markers: Dictionary = {}
var yaw := 1.03
var pitch := 0.29
var zoom := 1.0
var target_point := Vector3.ZERO


# Difference large inertial coordinates as doubles before converting to Vector3.
func local_position(xyz: PackedFloat64Array, point: int, origin: int) -> Vector3:
	return Vector3(xyz[point + 1] - xyz[origin + 1], xyz[point + 2] - xyz[origin + 2],
			xyz[point] - xyz[origin])


func update_world(state: Dictionary, xyz: PackedFloat64Array) -> void:
	var origin := -1
	var has_player := false
	for i in state.bodies.size():
		var body: Dictionary = state.bodies[i]
		if body.id == state.player:
			origin = i * 3
			has_player = true
			break
		if origin < 0 and body.primary != "":
			origin = i * 3
	origin = maxi(origin, 0)
	markers.clear()
	target_point = Vector3.ZERO
	moon.visible = false
	for i in state.bodies.size():
		var body: Dictionary = state.bodies[i]
		var offset := local_position(xyz, i * 3, origin)
		if body.id == "moon" and not offset.is_zero_approx():
			var angular_scale := moon_backdrop_distance / offset.length()
			moon.position = offset * angular_scale
			moon.scale = Vector3.ONE * float(body.radius) * angular_scale
			moon.visible = true
		if body.primary == "":
			continue
		if body.id == state.traffic and has_player:
			target_point = offset
		if offset.length_squared() >= flight_range_m * flight_range_m:
			continue
		fleet.place(body.id, offset, float(body.radius))
		if body.id == state.player or body.id == state.traffic:
			markers[body.id] = offset
	fleet.upload()
	update_camera()


func update_camera() -> void:
	var center := target_point.limit_length(290) * 0.5
	var distance := clampf(38 + target_point.length() * 0.94, 38, 340) * zoom
	var direction := Vector3(sin(yaw)*cos(pitch), sin(pitch), cos(yaw)*cos(pitch))
	camera.position = center + direction * distance
	camera.look_at(center, Vector3.UP)
	camera_changed.emit()


func rotate_view(delta: Vector2) -> void:
	yaw -= delta.x * 0.007
	pitch = clampf(pitch + delta.y * 0.007, -1.32, 1.32)
	update_camera()


func magnify(multiplier: float) -> void:
	zoom = clampf(zoom * multiplier, 0.25, 3.0)
	update_camera()
