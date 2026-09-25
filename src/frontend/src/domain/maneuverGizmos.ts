import * as THREE from "three";

const LAYER = 7;
export interface GizmoHit { nodeId: string; handleId?: string }
export interface GizmoStyle { fill: string; selectedText: string }

/** Scene-owned billboards. Their size is in CSS pixels; their anchors remain 3D. */
export function createManeuverGizmos(scene: THREE.Scene, camera: THREE.Camera) {
  const group = new THREE.Group();
  group.name = "maneuver-gizmos";
  scene.add(group);
  camera.layers.enable(LAYER);
  const raycaster = new THREE.Raycaster();
  raycaster.layers.set(LAYER);
  const sprites = new Map<string,THREE.Sprite>();
  const textures = new Map<string,THREE.CanvasTexture>();
  const live = new Set<string>();
  let width = 1, height = 1;
  let style: GizmoStyle = { fill: "#ffffff", selectedText: "#ffffff" };

  function texture(label: string, color: string, circle: boolean, selected: boolean): THREE.CanvasTexture {
    const key = JSON.stringify([label,color,circle,selected,style.fill,style.selectedText]);
    const cached = textures.get(key);
    if (cached) return cached;
    const canvas = document.createElement("canvas");
    canvas.width = circle ? 64 : 96; canvas.height = circle ? 64 : 76;
    const ctx = canvas.getContext("2d")!;
    ctx.scale(3,3);
    ctx.beginPath();
    if (circle) ctx.arc(32/3,32/3,9,0,Math.PI*2);
    else ctx.roundRect(1,1,30,23,7);
    ctx.fillStyle = selected ? color : style.fill; ctx.fill();
    ctx.strokeStyle = color; ctx.lineWidth = 1.8; ctx.stroke();
    ctx.fillStyle = selected ? style.selectedText : color;
    ctx.font = "bold 11px sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.fillText(label,canvas.width/6,canvas.height/6);
    const result = new THREE.CanvasTexture(canvas);
    result.colorSpace = THREE.SRGBColorSpace;
    textures.set(key,result);
    return result;
  }
  function atPixel(x: number, y: number, depth: number): THREE.Vector3 {
    return new THREE.Vector3(x/width*2-1,1-y/height*2,depth).unproject(camera);
  }
  return {
    begin(w: number, h: number, visible: boolean, nextStyle?: GizmoStyle) { width=w; height=h; live.clear(); group.visible=visible; if (nextStyle) style=nextStyle; },
    place(key: string, hit: GizmoHit, anchor: THREE.Vector3, x: number, y: number, label: string, color: string, circle: boolean, selected = false, stale = false) {
      live.add(key);
      let sprite = sprites.get(key);
      if (!sprite) {
        sprite = new THREE.Sprite(new THREE.SpriteMaterial({transparent:true,depthTest:false,depthWrite:false}));
        sprite.layers.set(LAYER); sprite.renderOrder = hit.handleId ? 1002 : 1001;
        group.add(sprite); sprites.set(key,sprite);
      }
      sprite.userData = hit;
      sprite.material.map = texture(label,color,circle,selected);
      sprite.material.opacity = stale ? .7 : 1;
      const depth = anchor.clone().project(camera).z;
      sprite.position.copy(atPixel(x,y,depth));
      const right=atPixel(x+(circle?22:32),y,depth),up=atPixel(x,y-(circle?22:76/3),depth);
      sprite.scale.set(right.distanceTo(sprite.position),up.distanceTo(sprite.position),1);
      sprite.updateMatrixWorld();
    },
    end() {
      for (const [key,sprite] of sprites) if (!live.has(key)) { group.remove(sprite); sprite.material.dispose(); sprites.delete(key); }
    },
    pick(x: number, y: number): GizmoHit | undefined {
      if (!group.visible) return;
      raycaster.setFromCamera(new THREE.Vector2(x/width*2-1,1-y/height*2),camera);
      const hits = raycaster.intersectObjects([...sprites.values()],false);
      const hit = hits.find(value=>value.object.userData.handleId) || hits[0];
      return hit?.object.userData as GizmoHit | undefined;
    },
    /** Drops cached billboards after a theme change; the next draw re-creates the ones in use. */
    clearTextures() {
      for (const item of textures.values()) item.dispose();
      textures.clear();
    },
    dispose() {
      scene.remove(group);
      for (const sprite of sprites.values()) sprite.material.dispose();
      for (const item of textures.values()) item.dispose();
      sprites.clear(); textures.clear();
    },
  };
}
