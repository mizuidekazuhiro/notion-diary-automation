import assert from "node:assert/strict";
import worker from "./index";

const date = (start: string) => ({ type: "date", date: { start } });
const expense = (id: string, day: string, amount: number | null, family = false) => ({
  id, created_time: "2026-12-11T03:48:00Z",
  properties: { Date: date(day), Amount: { type: "number", number: amount }, FamilyCard: { type: "checkbox", checkbox: family } },
});
const late = expense("late", "2026-12-10T18:00:00+09:00", 21000);
const today = expense("today", "2026-12-11", 500);
const family = expense("family", "2026-12-10", 5000, true);
const income = {
  ...expense("salary", "2026-12-11", 0),
  properties: {
    Date: date("2026-12-11"), "Received At": { type: "date", date: null },
    Amount: { type: "number", number: null }, Income: { type: "number", number: 9000 },
    FamilyCard: { type: "checkbox", checkbox: false },
  },
};
let firstPage = [late, family, income];
let secondPage = [late, today];
const stored = new Map<string, { total: number; relation: string[] }>();
const original = globalThis.fetch;
globalThis.fetch = async (input, init) => {
  const path = new URL(input.toString()).pathname;
  const body = init?.body ? JSON.parse(String(init.body)) : {};
  if (path === "/v1/databases/expense-test/query") {
    assert.equal(body.filter.or.length, 3);
    assert.deepEqual(body.filter.or[1].and[0], { property: "Date", date: { is_empty: true } });
    return Response.json(body.start_cursor
      ? { results: secondPage, has_more: false }
      : { results: firstPage, has_more: true, next_cursor: "page-2" });
  }
  if (path === "/v1/databases/daily-expense-test") {
    return Response.json({ properties: { "Expenses total": { type: "number" }, Expenses: { type: "relation" } } });
  }
  if (path === "/v1/databases/daily-expense-test/query") {
    const day = body.filter.or[0].date.equals;
    return Response.json({ results: [{ id: day, properties: { Date: date(day), "Target Date": date(day) } }], has_more: false });
  }
  if (path.startsWith("/v1/pages/") && init?.method === "PATCH") {
    stored.set(path.split("/").at(-1)!, {
      total: body.properties["Expenses total"].number,
      relation: body.properties.Expenses.relation.map((item: { id: string }) => item.id),
    });
    return Response.json({});
  }
  throw new Error("Unexpected Notion operation: " + path);
};

async function ingest(day: string) {
  const response = await worker.fetch(new Request("https://worker.example/execute/api/daily_log/ingest_expenses", {
    method: "POST", headers: { authorization: "Bearer worker", "content-type": "application/json" },
    body: JSON.stringify({ target_date: day }),
  }), {
    WORKERS_BEARER_TOKEN: "worker", NOTION_TOKEN: "notion", DAILY_LOG_DB_ID: "daily-expense-test",
    EXPENSES_DB_ID: "expense-test", EXPENSES_DAY_START_HOUR: "5",
  } as any);
  return response;
}
try {
  assert.equal((await ingest("2026-12-10")).status, 200);
  const mixed = await ingest("2026-12-11");
  assert.equal(mixed.status, 200);
  const result = await mixed.json() as any;
  assert.equal(result.expenses_count, 1);
  assert.equal(result.expenses_total, 500);
  assert.deepEqual(result.expenses_page_ids, ["today"]);
  assert.deepEqual(stored.get("2026-12-10"), { total: 21000, relation: ["late"] });
  assert.deepEqual(stored.get("2026-12-11"), { total: 500, relation: ["today"] });
  firstPage = [expense("late", "2026-12-11", 2000), family];
  secondPage = [];
  assert.equal((await ingest("2026-12-10")).status, 200);
  assert.equal((await ingest("2026-12-11")).status, 200);
  assert.equal((await ingest("2026-12-11")).status, 200);
  assert.deepEqual(stored.get("2026-12-10"), { total: 0, relation: [] });
  assert.deepEqual(stored.get("2026-12-11"), { total: 2000, relation: ["late"] });
  firstPage = [income];
  const onlyIncome = await ingest("2026-12-11");
  assert.equal(onlyIncome.status, 200);
  assert.equal((await onlyIncome.json() as any).expenses_count, 0);
  assert.deepEqual(stored.get("2026-12-11"), { total: 0, relation: [] });
  firstPage = [expense("unknown", "2026-12-11", null)];
  assert.equal((await ingest("2026-12-11")).status, 409);
  assert.deepEqual(stored.get("2026-12-11"), { total: 0, relation: [] });
} finally {
  globalThis.fetch = original;
}
