import assert from "node:assert/strict";
import { mergeIngestSourceStatus } from "./source_status";
const before = JSON.stringify({ study: { status: "confirmed_zero" } });
function from(status: string, available_fields: string[] = []) {
  return JSON.parse(mergeIngestSourceStatus(JSON.stringify({raw:{health:{status,available_fields}}}), before)!);
}
assert.equal(from("failed").sleep.status, "query_failed");
assert.equal(from("no_data").sleep.status, "missing");
assert.equal(from("degraded", ["weight"]).sleep.status, "missing");
assert.equal(from("degraded", ["sleep_duration_min"]).sleep.status, "observed");
assert.equal(from("degraded", ["kcal"]).nutrition.status, "observed");
assert.equal(from("failed").study.status, "confirmed_zero");
assert.equal(from("stale", ["sleep_duration_min", "kcal"]).sleep.status, "stale");
assert.equal(from("stale", ["sleep_duration_min", "kcal"]).nutrition.status, "stale");
assert.equal(mergeIngestSourceStatus(undefined, before), null);
const timestampOnly = JSON.parse(mergeIngestSourceStatus(JSON.stringify({ raw: { health: {
  status: "no_data", available_fields: [], payload: { health_quality: { source_availability: { sleep: { status: "observed" } } } },
} } }), before)!);
assert.equal(timestampOnly.sleep.status, "observed");
assert.equal(timestampOnly.nutrition.status, "missing");

const prior = {
  workout: { status: "observed" },
  study: { status: "confirmed_zero" },
  other: { status: "partial" },
};
const raw = { health: { status: "ok", available_fields: ["sleep_duration_min", "kcal"] } };
const snapshot = { tasks: "confirmed_zero", health: "observed", expenses: "missing", workout: "not_configured" };
const merge = (input: unknown, previous = JSON.stringify(prior)) =>
  JSON.parse(mergeIngestSourceStatus(JSON.stringify(input), previous)!);
const legacy = merge({ raw });
const input = { raw, source_status: snapshot };
const saved = merge(input);
assert.deepEqual(saved, { ...legacy, ingest_source_status: snapshot });
assert.deepEqual(saved.workout, prior.workout);
assert.deepEqual(saved.study, prior.study);
assert.deepEqual(saved.other, prior.other);
assert.deepEqual(merge(input, JSON.stringify(saved)), saved);
assert.deepEqual(merge({ raw }, JSON.stringify(saved)), saved);

for (const state of ["failed", "unconfirmed", "missing", "stale", "partial", "observed", "confirmed_zero"]) {
  const values = { tasks: state, health: "partial", expenses: state, workout: state };
  assert.deepEqual(merge({ raw, source_status: values }).ingest_source_status, values);
}
const unknown = { tasks: "unconfirmed", health: "unconfirmed", expenses: "unconfirmed", workout: "unconfirmed" };
for (const invalid of [null, [], 0, false, "observed", {}, {
  tasks: "not_configured", health: "confirmed_zero", expenses: ["observed"], workout: "future", extra: "ignore",
}]) {
  assert.deepEqual(merge({ raw, source_status: invalid }, JSON.stringify(saved)),
    { ...legacy, ingest_source_status: unknown });
}
assert.deepEqual(merge({ source_status: { tasks: "missing" } }, JSON.stringify(saved)),
  { ...legacy, ingest_source_status: { ...unknown, tasks: "missing" } });
assert.deepEqual(merge({ raw: { health: { status: "future", available_fields: ["kcal"] } }, source_status: snapshot },
  JSON.stringify(saved)), { ...legacy, ingest_source_status: { ...snapshot, health: "unconfirmed" } });
assert.deepEqual(merge({ raw: { health: { status: "failed" } }, source_status: snapshot }).ingest_source_status,
  { ...snapshot, health: "unconfirmed" });
assert.deepEqual(merge({ raw, source_status: { ...snapshot, study: "observed", extra: "ignored" } }), saved);
assert.deepEqual(merge(input, "null").ingest_source_status, snapshot);
assert.deepEqual(merge(input, "{").ingest_source_status, snapshot);
assert.equal(mergeIngestSourceStatus("{", before), null);
assert.equal(mergeIngestSourceStatus("{}", before), null);
