shader_type spatial;
render_mode specular_disabled;

varying vec3 local_normal;

float hash(vec3 p) {
	p = fract(p * 0.31831 + vec3(0.13, 0.21, 0.39));
	p *= 17.0;
	return fract(p.x * p.y * p.z * (p.x + p.y + p.z));
}

float terrain(vec3 p) {
	vec3 i = floor(p), f = fract(p);
	f = f * f * (3.0 - 2.0 * f);
	return mix(mix(mix(hash(i), hash(i + vec3(1,0,0)), f.x),
	               mix(hash(i + vec3(0,1,0)), hash(i + vec3(1,1,0)), f.x), f.y),
	           mix(mix(hash(i + vec3(0,0,1)), hash(i + vec3(1,0,1)), f.x),
	               mix(hash(i + vec3(0,1,1)), hash(i + vec3(1,1,1)), f.x), f.y), f.z);
}

void vertex() {
	local_normal = NORMAL;
}

void fragment() {
	vec3 n = normalize(local_normal);
	float plains = smoothstep(0.29, 0.72, terrain(n * 5.0) + 0.24 * terrain(n * 15.0));
	float grain = terrain(n * 83.0) * 0.105 + terrain(n * 310.0) * 0.035;
	ALBEDO = mix(vec3(0.085, 0.108, 0.143), vec3(0.42, 0.44, 0.46), plains) + grain;
	ROUGHNESS = 1.0;
}
