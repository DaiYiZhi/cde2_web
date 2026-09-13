/** Apply the latest input at most once per animation frame; never lose pointerup. */
export function createFrameCoalescer<T>(apply: (value: T) => void,
  request: (callback: FrameRequestCallback) => number = requestAnimationFrame,
  cancel: (id: number) => void = cancelAnimationFrame) {
  let frame: number | null = null;
  let pending: { value: T } | null = null;
  function flush(): void {
    if (frame !== null) cancel(frame);
    frame = null;
    const next = pending;
    pending = null;
    if (next) apply(next.value);
  }
  return {
    push(value: T): void {
      pending = { value };
      if (frame === null) frame = request(flush);
    },
    flush,
    clear(): void {
      if (frame !== null) cancel(frame);
      frame = null; pending = null;
    },
  };
}
