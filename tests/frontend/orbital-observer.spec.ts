import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { expect, test } from '../../src/frontend/test-support/playwright';

test('browser evidence retires only acknowledged terminal rows and preserves new events', async ({ page }) => {
  const source = await readFile(resolve(__dirname, '../../tools/benchmarks/orbital_browser_observer.mjs'), 'utf8');
  await page.goto('/static/');
  await page.addScriptTag({ content: source.replace('export function installProbe', 'function installProbe')
    + '\ninstallProbe({retention: "bounded"});' });
  const result = await page.evaluate(() => {
    const b = (globalThis as any).__rail;
    const product = { tracks: [[1, 2, 3]], revision: 4 };
    b.state = () => ({ displayPreview: product, predictionFeedback: { desiredRevision: 4 } });
    const row = (id: string, terminal: boolean, frames = 0) => ({ request: { request_id: id,
      command: 'maneuver.preview', edit_revision: 4 }, terminal: terminal ? 1 : null,
      pending_frames: frames, path_sha_input: 'M 1 2 L 3 4', full_frame: terminal ? 2 : null });
    b.rows.done = row('done', true);
    b.rows.active = row('active', false);
    b.rows.frame = row('frame', true, 1);
    b.commands.push({ at: 1 }); b.edits.push({ at: 1 });
    const exported = b.export();
    const beforeAck = b.counts();
    let rejected = false;
    try { b.ack({ ids: ['done', 'active'], commands: 0, edits: 0, frames: 0 }); } catch { rejected = true; }
    const atomic = !!b.rows.done;
    b.commands.push({ at: 2 }); b.edits.push({ at: 2 });
    b.last = { row: b.rows.done, kind: 'final' };
    b.ack({ ids: exported.rows.map((r: any) => r.request.request_id), commands: 1, edits: 1, frames: 0 });
    const after = { ids: Object.keys(b.rows), commands: b.commands.slice(), edits: b.edits.slice(), last: b.last };
    b.rows.active.terminal = 3; b.rows.active.full_frame = 4; b.rows.frame.pending_frames = 0;
    b.ack({ ids: b.export().rows.map((r: any) => r.request.request_id), commands: 1, edits: 1, frames: 0 });
    for (let i = 0; i < 1000; i++) {
      b.rows[String(i)] = row(String(i), true);
      const batch = b.export();
      b.ack({ ids: batch.rows.map((r: any) => r.request.request_id), commands: 0, edits: 0, frames: 0 });
    }
    return { exported: exported.rows.map((r: any) => r.request.request_id), beforeAck,
      rejected, atomic, after, final: b.counts(), total: b.totals.rows, product };
  });
  expect(result.exported).toEqual(['done']);
  expect(result.beforeAck.rows).toBe(3);
  expect(result.rejected && result.atomic).toBe(true);
  expect(result.after).toEqual({ ids: ['active', 'frame'], commands: [{ at: 2 }], edits: [{ at: 2 }], last: null });
  expect(result.final).toEqual({ rows: 0, commands: 0, edits: 0, frames: 0, path_chars: 0, last_packet: false });
  expect(result.total).toBe(1003);
  expect(result.product).toEqual({ tracks: [[1, 2, 3]], revision: 4 });
});

test('prediction ACK cannot retire an in-flight observer row or retain a preview packet', async ({ page }) => {
  const source = await readFile(resolve(__dirname, '../../tools/benchmarks/orbital_browser_observer.mjs'), 'utf8');
  await page.goto('/static/');
  await page.evaluate(() => {
    (globalThis as any).Worker = class {
      receive: any;
      set onmessage(value: any) { this.receive = value; }
    };
  });
  await page.addScriptTag({ content: source.replace('export function installProbe', 'function installProbe')
    + '\ninstallProbe({retention: "bounded"});' });
  const result = await page.evaluate(() => {
    const b = (globalThis as any).__rail;
    b.state = () => ({ predictionFeedback: { desiredRevision: 2 } });
    const row = b.rows.r = { request: { request_id: 'r', command: 'maneuver.preview', edit_revision: 1 },
      main: [], geometry: [], pending_frames: 0, terminal: null as number | null };
    const worker: any = new Worker('unused'); worker.onmessage = () => {};
    const emit = (packet: any) => worker.receive({ data: { event: { request_id: 'r', ok: true, ...packet } } });
    emit({ queued: true }); emit({});
    const ack = { terminal: !!row.terminal, exported: b.export().rows.length };
    emit({ progress: true, trajectory: { kind: 'chunk' }, preview: { times_s: [1, 2] } });
    const chunk = { terminal: !!row.terminal, packetHeld: !!b.last.packet };
    emit({ trajectory: { kind: 'final' }, preview: { complete: true } });
    return { ack, chunk, final: { terminal: !!row.terminal, exported: b.export().rows.length, packetHeld: !!b.last.packet },
      messages: row.main.length };
  });
  expect(result).toEqual({ ack: { terminal: false, exported: 0 }, chunk: { terminal: false, packetHeld: false },
    final: { terminal: true, exported: 1, packetHeld: false }, messages: 4 });
});
