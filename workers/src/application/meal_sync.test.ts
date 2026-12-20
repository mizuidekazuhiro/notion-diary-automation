import assert from "node:assert/strict";
import worker, { __test__ } from "../index";
import { mergeIngestSourceStatus } from "../domain/source_status";
import { isMealManaged } from "./meal_sync";

const day = "2028-04-01";
const env = {
  PFC_MODE: "LIVE", PFC_CUTOVER_DATE: day, PFC_SYNC_TOKEN: "t".repeat(32),
  PFC_HEALTH_DATA_SOURCE_ID: "a".repeat(32), PFC_DAILY_DATA_SOURCE_ID: "b".repeat(32),
  HEALTH_DB_ID: "c".repeat(32), DAILY_LOG_DB_ID: "d".repeat(32),
  WORKERS_BEARER_TOKEN: "other", NOTION_TOKEN: "fake", INBOX_DB_ID: "", TASK_DB_ID: "",
};
const values = { Kcal: 625, Protein: 56.5, Fat: 15.2, Carb: 65.2 };
const half = { Kcal: 350, Protein: 31.5, Fat: 10.2, Carb: 32.7 };
const payload = { target_date: day, values, previous: null };

function page(health: boolean) {
  const properties: Record<string, any> = {
    [health ? "Date" : "Target Date"]: { type: "date", date: { start: day } },
    "Meal summary": { type: "rich_text", rich_text: [] },
  };
  for (const [key, number] of Object.entries(values)) properties[key] = { type: "number", number: health ? number : null };
  return {
    id: (health ? "e" : "f").repeat(32), properties,
    parent: {
      data_source_id: health ? env.PFC_HEALTH_DATA_SOURCE_ID : env.PFC_DAILY_DATA_SOURCE_ID,
      database_id: health ? env.HEALTH_DB_ID : env.DAILY_LOG_DB_ID,
    },
  };
}

const input = page(true), output = page(false);
const call = (body: object = payload, overrides = {}, token = env.PFC_SYNC_TOKEN) => worker.fetch(
  new Request("https://example.test/execute/api/daily_log/sync_meal_pfc", {
    method: "POST", headers: { authorization: "Bearer " + token }, body: JSON.stringify(body),
  }), { ...env, ...overrides },
);

let reads = 0, writes = 0, fault = "";
const originalFetch = globalThis.fetch;
globalThis.fetch = async (url, init) => {
  const body = JSON.parse(String(init?.body));
  if (init?.method === "POST") {
    ++reads;
    if (fault === "429") return new Response(null, { status: 429 });
    const health = String(url).endsWith(env.PFC_HEALTH_DATA_SOURCE_ID + "/query");
    assert.equal(String(url), "https://api.notion.com/v1/data_sources/" + (health ? env.PFC_HEALTH_DATA_SOURCE_ID : env.PFC_DAILY_DATA_SOURCE_ID) + "/query");
    assert.deepEqual(body.filter, { property: health ? "Date" : "Target Date", date: { equals: day } });
    const row = health ? input : output;
    const duplicate = health ? fault === "duplicate_health" : fault === "duplicate_daily";
    const missing = !health && fault === "missing_daily";
    return Response.json({ results: duplicate ? [row, row] : missing ? [] : [row], has_more: false });
  }
  ++writes;
  assert.equal(String(url), "https://api.notion.com/v1/pages/" + output.id);
  assert.equal(init?.method, "PATCH");
  assert.deepEqual(Object.keys(body.properties).sort(), ["Carb", "Fat", "Kcal", "Meal summary", "Protein"]);
  if (fault !== "stale") {
    for (const k of Object.keys(values)) output.properties[k].number = body.properties[k].number;
    output.properties["Meal summary"].rich_text = body.properties["Meal summary"].rich_text.map(
      (item: any) => ({ plain_text: item.text.content }),
    );
  }
  if (fault === "timeout") throw new Error("uncertain");
  return Response.json({});
};

try {
  assert.equal(isMealManaged(env, "2028-03-31"), false);
  assert.equal((await call(payload, { PFC_MODE: "OFF" })).status, 404);
  assert.equal((await call(payload, { PFC_MODE: "SHADOW" })).status, 404);
  assert.equal((await call(payload, {}, "other")).status, 401);
  assert.equal((await call(payload, { PFC_CUTOVER_DATE: "2028-04-02" })).status, 400);
  assert.equal((await call({ ...payload, target_date: "2028-04-31" })).status, 400);
  assert.equal((await call({ ...payload, values: { ...values, Fat: -1 } })).status, 400);
  assert.equal((await call({ ...payload, values: null })).status, 400);
  assert.equal((await call(payload, { HEALTH_DB_ID: undefined })).status, 503);
  assert.equal(reads, 0);
  assert.equal((await call(payload, { HEALTH_DB_ID: "1".repeat(32) })).status, 409);
  assert.equal((await call({ ...payload, values: half })).status, 409);
  for (fault of ["duplicate_daily", "duplicate_health", "missing_daily"]) {
    assert.equal((await call()).status, 409);
  }
  fault = "429";
  assert.equal((await call()).status, 503);
  assert.equal(writes, 0);
  fault = "stale";
  assert.equal((await call()).status, 409);
  fault = "timeout";
  assert.equal((await call()).status, 503);
  fault = "";
  assert.deepEqual(await (await call()).json(), { ok: true, values });
  assert.equal(writes, 2); // the uncertain write was verified, never repeated
  assert.equal(output.properties["Meal summary"].rich_text[0].plain_text, "P: 56.5g / F: 15.2g / C: 65.2g | 625 kcal");
  for (const [k, n] of Object.entries(half)) input.properties[k].number = n;
  assert.equal((await call({ ...payload, values: half })).status, 409);
  assert.equal((await call({ ...payload, values: half, previous: values })).status, 200);
  for (const k of Object.keys(half)) input.properties[k].number = null;
  output.properties.Fat.number = 8;
  const clear = { ...payload, values: null, previous: half };
  assert.equal((await call(clear)).status, 409);
  output.properties.Fat.number = half.Fat;
  assert.equal((await call(clear)).status, 200);
  assert.equal((await call(clear)).status, 200);
  assert.equal(writes, 4);
  for (const k of Object.keys(values)) assert.equal(output.properties[k].number, null);
  assert.deepEqual(output.properties["Meal summary"].rich_text, []);
} finally {
  globalThis.fetch = originalFetch;
}

const status = mergeIngestSourceStatus(JSON.stringify({ raw: { health: {
  status: "ok", available_fields: ["kcal", "protein", "fat", "carb"],
} } }), "{}");
assert.equal(JSON.parse(status!).sleep.status, "missing");
const patch = __test__.buildHealthNutritionPatchProperties({
  dailyLogProperties: { Weight: { type: "number" }, Kcal: { type: "number" }, "Meal summary": { type: "rich_text" } },
  propertyNames: { weight: "Weight", kcal: "Kcal" } as any, mealManaged: true,
  weight: 70, kcal: 625, protein: null, fat: null, carb: null,
});
assert.deepEqual(patch.properties, { Weight: { number: 70 } });
console.log("meal_sync tests passed");
