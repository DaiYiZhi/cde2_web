export function installProbe(options) {
  const { diagnostic = false, retention = 'bounded' } = options;
  const now = () => performance.now(), raf = requestAnimationFrame.bind(window);
  const b = globalThis.__rail = { rows: {}, commands: [], edits: [], last: null, connections: 0 };
  b.retention = retention;
  b.totals = { rows: 0, commands: 0, edits: 0, frames: 0 };
  b.counts = () => {
    const rows = Object.values(b.rows);
    return { rows: rows.length, commands: b.commands.length, edits: b.edits.length,
      path_chars: rows.reduce((n, row) => n + (row.path_sha_input?.length || 0), 0),
      last_packet: !!b.last?.packet, frames: b.frames.length };
  };
  // Called only after an endpoint has been captured. Export first, acknowledge
  // only after the external JSONL append succeeds. Never clear product state.
  b.export = () => ({ rows: Object.values(b.rows).filter(row => row.terminal && !row.pending_frames
      && !(b.last?.row === row && !row.full_frame && row.request.command === 'maneuver.preview'
        && row.request.edit_revision === b.state().predictionFeedback.desiredRevision)),
    commands: b.commands.slice(), edits: b.edits.slice(), frames: b.frames.slice() });
  b.ack = batch => {
    for (const id of batch.ids) {
      const row = b.rows[id];
      if (!row || !row.terminal || row.pending_frames) throw Error('Cannot retire in-flight observation');
    }
    for (const id of batch.ids) {
      const row = b.rows[id];
      if (b.last?.row === row) b.last = null;
      delete b.rows[id]; b.totals.rows++;
    }
    for (const key of ['commands', 'edits', 'frames']) {
      b[key].splice(0, batch[key]); b.totals[key] += batch[key];
    }
    return b.counts();
  };
  b.frames = [];
  if (diagnostic) globalThis.requestAnimationFrame = callback => raf(time => {
    const at = now(); callback(time); b.frames.push({ at, end: now() });
  });
  b.stores = () => document.querySelector("#app").__vue_app__.config.globalProperties.$pinia._s;
  b.port = () => b.stores().get("maneuver-interaction").port;
  b.state = () => b.port().readonlyState.snapshot();
  b.delta = async value => {
    const at = now(), before = b.state();
    await b.port().execute({ op: "delta", id: "node-0", value: [0, value, 0], reference: "earth" });
    b.edits.push({ at, value, revision: b.state().predictionFeedback.desiredRevision,
      busy: before.busy, purpose: before.predictionFeedback.purpose,
      phase: before.predictionFeedback.phase, gesture: before.predictionFeedback.gestureActive });
    return at;
  };
  class Socket extends WebSocket {
    constructor(...args) {
      super(...args); b.connections++;
      if (diagnostic) this.addEventListener('message', event => {
        const at = now();
        if (typeof event.data !== 'string') return;
        const id = /"request_id"\s*:\s*"([^"]+)"/.exec(event.data)?.[1];
        const row = b.rows[id];
        if (row) (row.received ||= []).push({ at,
          kind: /"kind"\s*:\s*"(chunk|final)"/.exec(event.data)?.[1],
          sequence: Number(/"sequence"\s*:\s*(\d+)/.exec(event.data)?.[1]),
          utf16_chars: event.data.length });
      });
    }
    send(raw) {
      const packet = JSON.parse(raw), at = now();
      b.commands.push({ at, packet });
      if (["maneuver.preview", "maneuver.reference"].includes(packet.command))
        b.rows[packet.request_id] = { request: packet, sent: at, main: [], geometry: [], pending_frames: 0 };
      return super.send(raw);
    }
  }
  globalThis.WebSocket = Socket;
  const NativeWorker = Worker;
  globalThis.Worker = class extends NativeWorker {
    set onmessage(callback) {
      super.onmessage = event => {
        const at = now(), packet = event.data?.event, row = b.rows[packet?.request_id];
        const entry = row ? { at, kind: packet.trajectory?.kind, progress: !!packet.progress,
          ok: packet.ok, code: packet.code, queued: !!packet.queued, sequence: packet.trajectory?.sequence } : null;
        callback.call(this, event);
        if (entry) {
          entry.end = now(); row.main.push(entry);
          if (diagnostic) entry.desired_revision = b.state().predictionFeedback.desiredRevision;
          if (diagnostic) queueMicrotask(() => { entry.vue_flush_end = now(); });
          const terminal = packet.trajectory?.kind === 'final' || packet.ok === false
            || !packet.trajectory && !!(packet.preview || packet.reference) && !entry.queued && !entry.progress;
          if (terminal) row.terminal = entry.end;
          if (packet.preview) b.last = retention === 'legacy' ? { row, packet, kind: packet.trajectory?.kind }
            : { row, kind: packet.trajectory?.kind };
        }
      };
    }
  };
  const measure = performance.measure.bind(performance);
  performance.measure = (name, ...args) => {
    const result = measure(name, ...args);
    if (name !== "cde2.maneuver.prediction-input-to-render" || !b.last) return result;
    const { row, kind } = b.last, state = b.state(), preview = state.displayPreview;
    if (row.full_frame || !preview || preview.edit_revision !== row.request.edit_revision
      || preview.edit_revision !== state.predictionFeedback.desiredRevision) return result;
    const element = document.querySelector('[data-testid="maneuver-candidate-track"]');
    const path = element?.getAttribute("d") || "";
    if (!path.includes("L")) return result;
    const box = element.getBBox();
    const interactive = row.request.purpose === 'interactive';
    if (interactive ? Math.hypot(box.width, box.height) < 16 : box.width < 16 || box.height < 16) return result;
    const at = now(), full = kind === "final" && preview.complete
      && (row.request.purpose === 'interactive' || !state.previewStale);
    row.geometry.push({ at, full, revision: preview.edit_revision, width: box.width, height: box.height });
    if (row.first_geometry == null) {
      row.first_geometry = at;
      row.pending_frames++;
      raf(() => { row.first_frame ??= now(); row.pending_frames--; });
    }
    if (full && row.full_geometry == null) {
      row.full_geometry = at;
      row.path_sha_input = path;
      row.display = { revision: preview.edit_revision, displayed_revision: state.predictionFeedback.displayedRevision,
        points: preview.times_s.length, coverage: [preview.coverage_start_s, preview.coverage_end_s],
        can_confirm: state.canConfirm, stale: state.previewStale, complete: preview.complete };
      row.pending_frames++;
      raf(() => { row.full_frame = now(); row.pending_frames--; });
    }
    return result;
  };
}

