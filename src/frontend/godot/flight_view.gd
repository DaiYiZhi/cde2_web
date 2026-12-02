extends Node3D

const MINT = Color("#70efd5")
const AMBER = Color("#ffbb73")
var camera := Camera3D.new()
var ships: Dictionary = {}
var moon := MeshInstance3D.new()
var yaw := 1.03
var pitch := 0.29
var zoom := 1.0
var target_point := Vector3.ZERO
var player_id := ""
var traffic_id := ""


func material(color: Color, glowing: bool = false) -> StandardMaterial3D:
	var result := StandardMaterial3D.new()
	result.albedo_color = color
	result.roughness = 0.62
	if glowing:
		result.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	return result


func part(parent: Node3D, mesh: Mesh, surface: Material, at: Vector3, dimensions: Vector3) -> MeshInstance3D:
	var node := MeshInstance3D.new()
	node.mesh = mesh
	node.material_override = surface
	node.position = at
	node.scale = dimensions
	parent.add_child(node)
	return node


func ship(accent: Color) -> Node3D:
	var root := Node3D.new()
	var hull := material(Color("#c9d4de"))
	var graphite := material(Color("#354354"))
	var stripe := material(accent, true)
	var nose := CylinderMesh.new()
	nose.top_radius = 0.10
	nose.bottom_radius = 0.95
	nose.height = 3.0
	nose.radial_segments = 8
	var tip := part(root, nose, hull, Vector3(2.85,0,0), Vector3.ONE)
	tip.rotation.z = -PI / 2
	part(root, BoxMesh.new(), hull, Vector3.ZERO, Vector3(3.5,1.7,1.9))
	part(root, BoxMesh.new(), graphite, Vector3(0.8,0.95,0), Vector3(1.5,0.26,1.35))
	for sign_z in [-1, 1]:
		part(root, BoxMesh.new(), graphite, Vector3(-0.5,0,1.95*sign_z), Vector3(2.4,0.24,2.4))
		part(root, BoxMesh.new(), hull, Vector3(-1.2,0,3.1*sign_z), Vector3(3.8,0.75,0.72))
		part(root, BoxMesh.new(), stripe, Vector3(-3.15,0,3.1*sign_z), Vector3(0.17,0.53,0.50))
	part(root, BoxMesh.new(), stripe, Vector3(-0.5,0.88,0), Vector3(0.38,0.08,1.95))
	return root


func _ready() -> void:
	var environment := Environment.new()
	environment.background_mode = Environment.BG_COLOR
	environment.background_color = Color("#081323")
	environment.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
	environment.ambient_light_color = Color("#92aac6")
	environment.ambient_light_energy = 0.50
	var surroundings := WorldEnvironment.new()
	surroundings.environment = environment
	add_child(surroundings)
	var sun := DirectionalLight3D.new()
	sun.rotation_degrees = Vector3(-26, -54, -12)
	sun.light_energy = 1.35
	add_child(sun)
	var stars := MultiMesh.new()
	stars.transform_format = MultiMesh.TRANSFORM_3D
	stars.use_colors = true
	var star := QuadMesh.new()
	star.size = Vector2(5,5)
	var glow := material(Color.WHITE, true)
	glow.billboard_mode = BaseMaterial3D.BILLBOARD_ENABLED
	glow.vertex_color_use_as_albedo = true
	star.material = glow
	stars.mesh = star
	stars.instance_count = 4000
	var random := RandomNumberGenerator.new()
	random.seed = 735
	for i in range(stars.instance_count):
		var azimuth := random.randf() * TAU
		var h := random.randf_range(-1, 1)
		var r := sqrt(1.0 - h*h)
		var point := Vector3(r*cos(azimuth), h, r*sin(azimuth)) * 5400
		var scale_factor := random.randf_range(0.5, 1.7)
		stars.set_instance_transform(i, Transform3D(Basis.IDENTITY.scaled(Vector3.ONE * scale_factor), point))
		stars.set_instance_color(i, Color("#b0c9ea") * random.randf_range(0.30, 0.91))
	var starfield := MultiMeshInstance3D.new()
	starfield.multimesh = stars
	add_child(starfield)
	var surface := ShaderMaterial.new()
	surface.shader = preload("res://lunar_surface.gdshader")
	var sphere := SphereMesh.new()
	sphere.radius = 1
	sphere.height = 2
	moon.mesh = sphere
	moon.material_override = surface
	add_child(moon)
	camera.fov = 51
	camera.near = 0.3
	camera.far = 6500
	add_child(camera)
	camera.current = true


# Difference large inertial coordinates as doubles before converting to Vector3.
func local_position(point: Array, origin: Array) -> Vector3:
	return Vector3(float(point[1])-float(origin[1]), float(point[2])-float(origin[2]),
			float(point[0])-float(origin[0]))


func update_world(state: Dictionary) -> void:
	player_id = state.player
	traffic_id = state.traffic
	var live := {}
	var origin: Array = state.bodies[0].position
	for body in state.bodies:
		if body.primary != "":
			live[body.id] = body.position
	if live.has(player_id):
		origin = live[player_id]
	elif not live.is_empty():
		origin = live.values()[0]
	for id in ships.keys():
		if not live.has(id):
			ships[id].queue_free()
			ships.erase(id)
	target_point = Vector3.ZERO
	for body in state.bodies:
		var offset := local_position(body.position, origin)
		if body.id == "moon":
			var angular_scale := 2100.0 / offset.length()
			moon.position = offset * angular_scale
			moon.scale = Vector3.ONE * float(body.radius) * angular_scale
		if body.primary == "":
			continue
		if not ships.has(body.id):
			var model := ship(MINT if body.id == player_id else AMBER)
			ships[body.id] = model
			add_child(model)
		var craft: Node3D = ships[body.id]
		craft.visible = offset.length() < 850
		if craft.visible:
			craft.position = offset
		if body.id == traffic_id and live.has(player_id):
			target_point = offset
	update_camera()


func update_camera() -> void:
	var center := target_point.limit_length(290) * 0.5
	var distance := clampf(38 + target_point.length() * 0.94, 38, 340) * zoom
	var direction := Vector3(sin(yaw)*cos(pitch), sin(pitch), cos(yaw)*cos(pitch))
	camera.position = center + direction * distance
	camera.look_at(center, Vector3.UP)


func rotate_view(delta: Vector2) -> void:
	yaw -= delta.x * 0.007
	pitch = clampf(pitch + delta.y * 0.007, -1.32, 1.32)
	update_camera()


func magnify(multiplier: float) -> void:
	zoom = clampf(zoom * multiplier, 0.25, 3.0)
	update_camera()
