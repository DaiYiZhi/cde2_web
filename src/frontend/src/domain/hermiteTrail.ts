export interface TrailKnot {
  t: number;
  x: number; y: number; z: number;
  vx: number; vy: number; vz: number;
}

export function hermiteAt(a: TrailKnot, b: TrailKnot, t: number): TrailKnot {
  const h = b.t-a.t, u = (t-a.t)/h;
  const p = (p0: number, p1: number, v0: number, v1: number) =>
    p0 + u*(u*(3-2*u)*(p1-p0) + h*(1-u)*((1-u)*v0-u*v1));
  const v = (p0: number, p1: number, v0: number, v1: number) =>
    6*u*(1-u)*(p1-p0)/h + (1-u)*(1-3*u)*v0 + u*(3*u-2)*v1;
  return { t, x:p(a.x,b.x,a.vx,b.vx), y:p(a.y,b.y,a.vy,b.vy), z:p(a.z,b.z,a.vz,b.vz),
    vx:v(a.x,b.x,a.vx,b.vx), vy:v(a.y,b.y,a.vy,b.vy), vz:v(a.z,b.z,a.vz,b.vz) };
}

type Vec = [number, number, number];
function midpoint(a: Vec, b: Vec): Vec {
  return [a[0]+(b[0]-a[0])*.5, a[1]+(b[1]-a[1])*.5, a[2]+(b[2]-a[2])*.5];
}
function deviation(a: Vec, control: Vec, b: Vec, u: number): number {
  return Math.hypot((control[0]-a[0])-u*(b[0]-a[0]), (control[1]-a[1])-u*(b[1]-a[1]),
    (control[2]-a[2])-u*(b[2]-a[2]));
}

/** Emit the end of each accepted Bézier chord. The caller reserves room for later knots. */
export function flattenHermite(a: TrailKnot, b: TrailKnot, tolerance: number, budget: number,
                               output: (p: Vec, time: number) => void): void {
  const h = (b.t-a.t)/3;
  function visit(p: Vec, q: Vec, r: Vec, s: Vec, t0: number, t1: number, depth: number, slots: number): number {
    const flat = .75*Math.max(deviation(p,q,s,1/3), deviation(p,r,s,2/3));
    if (flat <= tolerance || depth === 8 || slots < 2) {
      output(s,t1);
      return 1;
    }
    const pq = midpoint(p,q), qr = midpoint(q,r), rs = midpoint(r,s);
    const left = midpoint(pq,qr), right = midpoint(qr,rs), center = midpoint(left,right);
    const middle = t0+(t1-t0)*.5;
    const used = visit(p,pq,left,center,t0,middle,depth+1,Math.floor(slots/2));
    return used + visit(center,right,rs,s,middle,t1,depth+1,slots-used);
  }
  visit([a.x,a.y,a.z], [a.x+h*a.vx,a.y+h*a.vy,a.z+h*a.vz],
    [b.x-h*b.vx,b.y-h*b.vy,b.z-h*b.vz], [b.x,b.y,b.z], a.t,b.t,0,budget);
}
