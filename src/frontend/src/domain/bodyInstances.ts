import * as THREE from "three";

// Small groups cost less as ordinary objects and keep their individual culling.
const MIN_INSTANCES = 32;

/** Draw opaque bodies sharing the same geometry and material in one call.
 * Source meshes keep their per-body transforms. Preview meshes keep Three's
 * transparent sort order in the scene. */
export class BodyInstances {
  private batches = new Map<string, { draw: THREE.InstancedMesh; members: THREE.Mesh[] }>();
  private readonly frustum = new THREE.Frustum();
  private readonly projection = new THREE.Matrix4();
  private readonly sphere = new THREE.Sphere();

  regroup(bodies: Iterable<THREE.Mesh>, parent: THREE.Group): void {
    const members = new Map<string, THREE.Mesh[]>();
    for (const mesh of bodies) {
      const material = mesh.material as THREE.MeshBasicMaterial;
      const key = `${mesh.geometry.id}:${material.uuid}`;
      const group = members.get(key);
      if (group) group.push(mesh);
      else members.set(key, [mesh]);
    }
    for (const [key, batch] of this.batches) {
      const count = members.get(key)?.length || 0;
      if (count >= MIN_INSTANCES && count <= batch.draw.instanceMatrix.count) continue;
      batch.draw.removeFromParent();
      batch.draw.dispose();
      this.batches.delete(key);
    }
    for (const [key, group] of members) {
      if (group.length < MIN_INSTANCES) {
        for (const mesh of group) if (!mesh.parent) parent.add(mesh);
        continue;
      }
      let batch = this.batches.get(key);
      if (!batch) {
        const first = group[0]!;
        const capacity = 2 ** Math.ceil(Math.log2(group.length));
        const draw = new THREE.InstancedMesh(first.geometry, first.material, capacity);
        draw.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
        draw.frustumCulled = false;
        draw.count = 0;
        parent.add(draw);
        batch = { draw, members: group };
        this.batches.set(key, batch);
      }
      batch.members = group;
      for (const mesh of group) mesh.removeFromParent();
    }
  }

  prepare(camera: THREE.Camera, parent: THREE.Group): void {
    if (!this.batches.size) return;
    camera.updateWorldMatrix(true, false);
    parent.updateWorldMatrix(true, false);
    this.projection.multiplyMatrices(camera.projectionMatrix, camera.matrixWorldInverse).multiply(parent.matrixWorld);
    this.frustum.setFromProjectionMatrix(this.projection);
    for (const { draw, members } of this.batches.values()) {
      if (!draw.geometry.boundingSphere) draw.geometry.computeBoundingSphere();
      const bounds = draw.geometry.boundingSphere!;
      let count = 0;
      for (const mesh of members) {
        if (!mesh.visible) continue;
        mesh.updateMatrix();
        this.sphere.copy(bounds).applyMatrix4(mesh.matrix);
        if (this.frustum.intersectsSphere(this.sphere)) draw.setMatrixAt(count++, mesh.matrix);
      }
      draw.count = count;
      if (count) {
        draw.instanceMatrix.clearUpdateRanges();
        draw.instanceMatrix.addUpdateRange(0, count * 16);
        draw.instanceMatrix.needsUpdate = true;
      }
    }
  }

  dispose(): void {
    for (const { draw } of this.batches.values()) {
      draw.removeFromParent();
      draw.dispose();
    }
    this.batches.clear();
  }
}
