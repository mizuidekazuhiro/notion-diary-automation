import assert from "node:assert/strict";
import worker, { __test__ } from "./index";
import { TITLE_PROPERTIES } from "./config/title_properties";

const {
  resolveLocationSummaryFields,
  extractMailMetadataFromProperties,
  normalizeFilesFromProperty,
  getFileUrlsFromProperty,
} = __test__;

(() => {
  const props = {
    "Location summary (GPT)": { rich_text: [{ plain_text: "GPT要約" }] },
    "Location summary": { rich_text: [{ plain_text: "Legacy要約" }] },
    "location_summary": { rich_text: [{ plain_text: "payload要約" }] },
  };
  const resolved = resolveLocationSummaryFields(props, {} as any);
  assert.equal(resolved.locationSummaryGpt, "GPT要約");
  assert.equal(resolved.locationSummary, "GPT要約");
  assert.equal(resolved.locationSummarySource, "location_summary_gpt");
})();

(() => {
  const props = {
    "Location summary": { rich_text: [{ plain_text: "Legacy要約" }] },
    "location_summary": { rich_text: [{ plain_text: "payload要約" }] },
  };
  const resolved = resolveLocationSummaryFields(props, {} as any);
  assert.equal(resolved.locationSummary, "Legacy要約");
  assert.equal(resolved.locationSummarySource, "location_summary_legacy");
})();

(() => {
  const filesProp = {
    files: [
      { name: "external-photo", type: "external", external: { url: "https://example.com/a.jpg" } },
      { name: "notion-file", type: "file", file: { url: "https://www.notion.so/image/abc?signed=1" } },
      { name: "broken-only-name" },
      { type: "external", external: {} },
    ],
  };
  const normalized = normalizeFilesFromProperty(filesProp as any);
  assert.equal(normalized.length, 2);
  const urls = getFileUrlsFromProperty(filesProp as any);
  assert.deepEqual(urls, ["https://example.com/a.jpg", "https://www.notion.so/image/abc?signed=1"]);
})();

(() => {
  const metadata = extractMailMetadataFromProperties({
    "Mail Input Hash": { rich_text: [{ plain_text: "abc123" }] },
    "Mail Input Snapshot": { rich_text: [{ plain_text: "{\"x\":1}" }] },
    "Mail Sent At": { date: { start: "2026-05-10T00:00:00+09:00" } },
    "Mail Version": { number: 3 },
  } as any);
  assert.equal(metadata.mailInputHash, "abc123");
  assert.equal(metadata.mailInputSnapshot, "{\"x\":1}");
  assert.equal(metadata.mailSentAt, "2026-05-10T00:00:00+09:00");
  assert.equal(metadata.mailVersion, 3);
})();

(() => {
  assert.deepEqual(normalizeFilesFromProperty(undefined), []);
  assert.deepEqual(getFileUrlsFromProperty(undefined), []);
  assert.deepEqual(normalizeFilesFromProperty({ files: [] } as any), []);
})();

const targetDate = "2000-01-01";
const title = (plain_text: string) => ({ title: [{ plain_text }] });
const date = { date: { start: targetDate } };
const richText = (plain_text: string) => ({ rich_text: [{ plain_text }] });
const lookupCases = [
  { id: "title-match", properties: { [TITLE_PROPERTIES.dailyLog]: title(`Daily Log｜${targetDate}`) } },
  { id: "target-date-match", properties: { "Target Date": date } },
  { id: "date-match", properties: { Date: date } },
  { id: "title-false-positive", properties: { [TITLE_PROPERTIES.dailyLog]: title(`Other note ${targetDate}`), Date: { date: { start: "2000-01-02" } } } },
];
const lookupFilter = {
  or: [
    { property: "Date", date: { equals: targetDate } },
    { property: "Target Date", date: { equals: targetDate } },
    { property: TITLE_PROPERTIES.dailyLog, title: { contains: targetDate } },
  ],
};
const env = { WORKERS_BEARER_TOKEN: "worker", NOTION_TOKEN: "notion", DAILY_LOG_DB_ID: "read-contract" } as any;
const schema = Object.fromEntries(__test__.buildDailyLogProperties(env).map(({ name, type }) => [name, { type }]));
const readDailyLog = () => worker.fetch(
  new Request(`https://worker.test/api/daily_log?date=${targetDate}`, { headers: { authorization: "Bearer worker" } }),
  env,
);

const originalFetch = globalThis.fetch;
try {
  for (const page of lookupCases) {
    const requests: unknown[] = [];
    globalThis.fetch = async (url, init) => {
      if (String(url).endsWith("/databases/read-contract")) return Response.json({ properties: schema });
      assert.ok(String(url).endsWith("/databases/read-contract/query"));
      assert.equal(init?.method, "POST");
      requests.push(JSON.parse(String(init?.body)));
      return Response.json({ results: [page], has_more: false });
    };
    const response = await readDailyLog();
    assert.equal(response.status, 200);
    const result = await response.json() as any;
    if (page.id === "title-false-positive") {
      assert.equal(result.found, false);
    } else {
      assert.equal(result.page_id, page.id);
    }
    assert.equal(requests.length, 1, "one Notion query for a single result page");
    assert.deepEqual(requests[0], { page_size: 100, filter: lookupFilter });
  }

  const [titleMatch, targetDateMatch, dateMatch] = lookupCases;
  const queries: unknown[] = [];
  const duplicate = { ...titleMatch, properties: { ...titleMatch.properties, Notes: richText("title-only note") } };
  const targetDuplicate = { ...targetDateMatch, properties: { ...targetDateMatch.properties, Notes: richText("saved note") } };
  const canonical = { ...dateMatch, properties: { ...dateMatch.properties, Diary: richText("saved diary") } };
  const merged = { ...canonical, properties: { ...canonical.properties, Notes: targetDuplicate.properties.Notes } };
  let mergedProperties: unknown;
  globalThis.fetch = async (url, init) => {
    if (String(url).endsWith("/databases/read-contract")) return Response.json({ properties: schema });
    if (String(url).endsWith("/query")) {
      const body = JSON.parse(String(init?.body));
      queries.push(body);
      return body.start_cursor
        ? Response.json({ results: [targetDuplicate, canonical, duplicate], has_more: false })
        : Response.json({ results: [duplicate], has_more: true, next_cursor: "second-page" });
    }
    assert.ok(String(url).endsWith("/pages/date-match"));
    if (init?.method === "PATCH") {
      assert.equal(mergedProperties, undefined);
      mergedProperties = JSON.parse(String(init.body)).properties;
    } else {
      assert.deepEqual(mergedProperties, { Notes: richText("saved note") });
    }
    return Response.json(merged);
  };
  const response = await readDailyLog();
  assert.equal(response.status, 200);
  const result = await response.json() as any;
  assert.equal(result.page_id, canonical.id);
  assert.equal(result.notes, "saved note");
  assert.deepEqual(mergedProperties, { Notes: richText("saved note") });
  assert.deepEqual(queries, [
    { page_size: 100, filter: lookupFilter },
    { page_size: 100, filter: lookupFilter, start_cursor: "second-page" },
  ]);

  const expenseIds = ["expense-1", "expense-2", "expense-3", "expense-4"];
  globalThis.fetch = async (url) => {
    const path = String(url);
    if (path.endsWith("/databases/read-contract")) return Response.json({ properties: schema });
    if (path.endsWith("/query")) {
      const page = { ...dateMatch, properties: {
        ...dateMatch.properties, Expenses: { relation: expenseIds.map((id) => ({ id })) },
      }};
      return Response.json({ results: [page], has_more: false });
    }
    const index = expenseIds.findIndex((id) => path.endsWith(`/pages/${id}`));
    assert.ok(index >= 0);
    return Response.json({ properties: {
      Merchant: richText(`店${index + 1}`),
      Amount: { number: 100 * (index + 1) },
      Date: { date: { start: index === 0 ? `${targetDate}T07:53:00+09:00` : targetDate } },
      "Received At": { date: { start: index === 1 ? `${targetDate}T08:05:00+09:00` : null } },
    } });
  };
  const expensesResponse = await readDailyLog();
  assert.equal(expensesResponse.status, 200);
  const { expenses } = await expensesResponse.json() as any;
  assert.equal(expenses.top.length, 3);
  assert.equal(expenses.remaining, 1);
  assert.equal(expenses.items.length, 4);
  assert.equal(expenses.items.find((item: { title: string }) => item.title === "店1").occurred_at,
    `${targetDate}T07:53:00+09:00`);
  assert.equal(expenses.items.find((item: { title: string }) => item.title === "店2").received_at,
    `${targetDate}T08:05:00+09:00`);
  const photoPage = { ...dateMatch, properties: {
    ...dateMatch.properties, "Meal Photos": { files: [
      { type: "file", name: "private-name", file: { url: "https://example.test/image?temporary=1" } },
      { type: "external", name: "external", external: { url: "https://example.test/photo.jpg" } },
    ] },
  } };
  globalThis.fetch = async (url) => String(url).endsWith("/query")
    ? Response.json({ results: [photoPage], has_more: false }) : Response.json({ properties: schema });
  env.PFC_MODE = "LIVE";
  env.PFC_CUTOVER_DATE = targetDate;
  const live = await (await readDailyLog()).json() as any;
  assert.equal(live.meal_pfc_managed, true);
  assert.deepEqual(live.meal_photos, [
    "https://www.notion.so/" + dateMatch.id.replaceAll("-", ""), "https://example.test/photo.jpg",
  ]);
  assert.doesNotMatch(JSON.stringify(live), /private-name|temporary=1/);
} finally {
  globalThis.fetch = originalFetch;
}

console.log("index.daily_log_read.test.ts: ok");
