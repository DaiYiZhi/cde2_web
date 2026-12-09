extends Node3D

@export var fallback_mesh: Mesh
@export var fallback_map_color: Color
var batches := {}
var by_body := {}
var default_style: Dictionary


class Batch extends MultiMeshInstance3D:
	var poses: Array[Transform3D] = []

	func _init(model: Mesh) -> void:
		multimesh = MultiMesh.new()
		multimesh.transform_format = MultiMesh.TRANSFORM_3D
		multimesh.mesh = model

	func upload() -> void:
		if poses.size() > multimesh.instance_count:
			multimesh.instance_count = nearest_po2(poses.size())
		for i in poses.size():
			multimesh.set_instance_transform(i, poses[i])
		multimesh.visible_instance_count = poses.size()
		poses.clear()


func _ready() -> void:
	configure({})


# Bind type IDs once per session. Meshes are loaded when they first enter the near view.
func configure(catalog: Dictionary) -> void:
	default_style = {"model": fallback_mesh.resource_path, "color": fallback_map_color}
	var styles := {}
	var used := {}
	var types: Dictionary = catalog.get("types", {})
	for key in types:
		var path: String = types[key].model
		used[path] = true
		styles[key] = {"model": path, "color": Color.from_string(types[key].map_color, fallback_map_color)}
	default_style = styles.get(catalog.get("default", ""), default_style)
	used[default_style.model] = true
	by_body.clear()
	var bindings: Dictionary = catalog.get("bindings", {})
	for id in bindings:
		by_body[id] = styles.get(bindings[id], default_style)
	for path in batches.keys():
		if not used.has(path):
			var old: Batch = batches[path]
			old.hide()
			old.queue_free()
			batches.erase(path)


func marker_color(id: String) -> Color:
	return by_body.get(id, default_style).color


func place(id: String, position_m: Vector3, radius_m: float) -> void:
	var path: String = by_body.get(id, default_style).model
	var batch: Batch = batches.get(path)
	if not batch:
		var model: Mesh
		if ResourceLoader.exists(path, "Mesh"):
			model = ResourceLoader.load(path, "Mesh") as Mesh
		if not model:
			push_warning("Ship %s could not load mesh %s; using the fallback mesh." % [id, path])
			model = fallback_mesh
		batch = Batch.new(model)
		batches[path] = batch
		add_child(batch)
	batch.poses.append(Transform3D(Basis.IDENTITY.scaled(Vector3.ONE * radius_m), position_m))


func upload() -> void:
	for batch: Batch in batches.values():
		batch.upload()
