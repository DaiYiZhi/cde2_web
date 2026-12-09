extends MultiMeshInstance3D

@export var star_count: int
@export var star_seed: int
@export var radius: float
@export var scale_range: Vector2
@export var brightness_range: Vector2
@export var star_color: Color


func _ready() -> void:
	var random := RandomNumberGenerator.new()
	random.seed = star_seed
	multimesh.instance_count = star_count
	for i in star_count:
		var azimuth := random.randf() * TAU
		var h := random.randf_range(-1, 1)
		var r := sqrt(1.0 - h*h)
		var point := Vector3(r*cos(azimuth), h, r*sin(azimuth)) * radius
		var scale_factor := random.randf_range(scale_range.x, scale_range.y)
		multimesh.set_instance_transform(i, Transform3D(Basis.IDENTITY.scaled(Vector3.ONE * scale_factor), point))
		multimesh.set_instance_color(i, star_color * random.randf_range(brightness_range.x, brightness_range.y))
