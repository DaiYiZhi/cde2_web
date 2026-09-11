/** The existing Three scene uses X / Z / -Y relative to simulation axes. */
export function toSceneAxes(v: readonly [number,number,number]): [number,number,number] {
  return [v[0],v[2],-v[1]];
}
export function fromSceneAxes(v: readonly [number,number,number]): [number,number,number] {
  return [v[0],-v[2],v[1]];
}
