// Shared by the actual in-page probe and its injected-fault test.
// previewStale means "not confirmable" in the production editor. A current
// progressive trajectory can already be valid visible geometry while it is true.
export function presentationState(snapshot, latest, hasGeometry, maximumRevision = -1) {
  const revision = snapshot.displayPreview?.edit_revision;
  const current = Boolean(hasGeometry && latest && Number.isInteger(revision)
    && revision === latest.revision && snapshot.predictionFeedback?.desiredRevision === latest.revision);
  return {
    revision,
    current,
    full: current && snapshot.displayPreview.complete === true && snapshot.canConfirm === true && !snapshot.previewStale,
    regressed: Boolean(hasGeometry && Number.isInteger(revision) && revision < maximumRevision && !snapshot.previewStale),
  };
}

/** Post-measurement only: inspect immutable chunks without flattening them. */
export function validateCoverage(snapshot, wire, spec, expectedBodies) {
  const preview = snapshot.displayPreview, errors = [];
  const chunks = preview?.trajectory_chunks || [];
  const points = chunks.reduce((sum, chunk) => sum + chunk.times_s.length, 0);
  const first = chunks[0]?.times_s[0], last = chunks.at(-1)?.times_s.at(-1);
  const bodies = Object.keys(chunks[0]?.tracks_m || {});
  const velocityBodies = Object.keys(chunks[0]?.velocities_m_s || {});
  const close = (a, b) => {
    if (!Number.isFinite(a) || !Number.isFinite(b)) return false;
    const ulp = value => {
      const v = Math.abs(value), data = new DataView(new ArrayBuffer(8));
      data.setFloat64(0, v); data.setBigUint64(0, data.getBigUint64(0) + 1n);
      return data.getFloat64(0) - v;
    };
    return a === b || Math.abs(a-b) <= 4 * Math.max(ulp(a), ulp(b));
  };
  const expectedEnd = preview?.time_s + spec.horizon_s;
  if (!wire || wire.purpose !== 'confirm' || wire.edit_revision !== preview?.edit_revision
      || wire.body_id !== snapshot.plan.body_id) errors.push('Final preview does not match the last confirm request');
  if (wire?.samples !== spec.samples || snapshot.samples !== spec.samples || points !== spec.samples)
    errors.push('Requested, wire, editor and delivered sample counts differ');
  if (wire?.horizon_s !== spec.horizon_s || snapshot.horizon !== spec.horizon_s)
    errors.push('Requested horizon was not preserved by editor and wire');
  if (!preview?.complete || !close(first, preview.time_s) || !close(first, preview.coverage_start_s)
      || !close(last, preview.coverage_end_s) || !close(last, preview.requested_end_s) || !close(last, expectedEnd))
    errors.push('Complete trajectory coverage differs from requested horizon (four-ULP endpoint tolerance)');
  if (new Set(bodies).size !== expectedBodies.length || expectedBodies.some(body => !bodies.includes(body)))
    errors.push('Delivered position bodies differ from the actual catalog');
  if (![snapshot.plan.body_id, wire?.reference_body_id].every(body => velocityBodies.includes(body)))
    errors.push('Requested spacecraft/reference velocities are missing');
  for (const chunk of chunks) {
    if (bodies.some(body => chunk.tracks_m[body]?.length !== chunk.times_s.length)
        || velocityBodies.some(body => chunk.velocities_m_s[body]?.length !== chunk.times_s.length)) {
      errors.push('Chunk coordinate rows do not match the delivered time grid'); break;
    }
  }
  return {errors,actual:{samples:points,output_points:points*bodies.length,chunk_count:chunks.length,
    body_ids:bodies,velocity_body_ids:velocityBodies,horizon_s:last-first,initial_time_s:preview?.time_s,
    first_time_s:first,last_time_s:last,coverage_start_s:preview?.coverage_start_s,coverage_end_s:preview?.coverage_end_s,
    requested_end_s:preview?.requested_end_s,expected_end_s:expectedEnd,complete:preview?.complete,
    sampling_kind:preview?.sampling_kind,endpoint_tolerance:'four ULPs of compared FP64 endpoint values',wire_request:wire}};
}
