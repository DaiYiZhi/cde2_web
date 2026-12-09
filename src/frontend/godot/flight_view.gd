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
func local_position(point: Array, origin: Array) -> Vector3:
	return Vector3(float(point[1])-float(origin[1]), float(point[2])-float(origin[2]),
			float(point[0])-float(origin[0]))


func update_world(state: Dictionary) -> void:
	var origin: Array = []
	var has_player := false
	for body in state.bodies:
		if body.id == state.player:
			origin = body.position
			has_player = true
			break
		if origin.is_empty() and body.primary != "":
			origin = body.position
	if origin.is_empty() and not state.bodies.is_empty():
		origin = state.bodies[0].position
	markers.clear()
	target_point = Vector3.ZERO
	moon.visible = false
	for body in state.bodies:
		var offset := local_position(body.position, origin)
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
