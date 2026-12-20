import { createNumberProperty, createRichTextProperty, getPlainTextFromRichText } from "../infrastructure/notion/property_values";

export interface MealSyncEnv {
  PFC_MODE?: string;
  PFC_CUTOVER_DATE?: string;
  PFC_SYNC_TOKEN?: string;
  PFC_HEALTH_DATA_SOURCE_ID?: string;
  PFC_DAILY_DATA_SOURCE_ID?: string;
  WORKERS_BEARER_TOKEN?: string;
  NOTION_TOKEN: string;
  DAILY_LOG_DB_ID: string;
  HEALTH_DB_ID?: string;
}

const nutrients = ["Kcal", "Protein", "Fat", "Carb"] as const;
type Totals = Record<typeof nutrients[number], number> | null;

function validDay(day: unknown): day is string {
  if (typeof day !== "string" || !/^20\d\d-\d\d-\d\d$/.test(day)) return false;
  const date = new Date(day + "T00:00:00Z");
  return Number.isFinite(date.valueOf()) && date.toISOString().startsWith(day);
}

export function isMealManaged(env: MealSyncEnv, day: string): boolean {
  return env.PFC_MODE === "LIVE" && validDay(env.PFC_CUTOVER_DATE) && day >= env.PFC_CUTOVER_DATE;
}

function validTotals(value: unknown): value is Totals {
  if (value === null) return true;
  if (!value || typeof value !== "object" || Array.isArray(value) || Object.keys(value).length !== 4) return false;
  return nutrients.every(key => {
    const n = (value as Record<string, unknown>)[key];
    return typeof n === "number" && Number.isFinite(n) && n >= 0 && n <= (key === "Kcal" ? 100000 : 10000);
  });
}

// Preserve the rounded daily macros without rounding grams a second time.
// An exact previous summary is also required before a correction or clear.
function summary(t: Totals) {
  return t ? `P: ${t.Protein}g / F: ${t.Fat}g / C: ${t.Carb}g | ${t.Kcal} kcal` : "";
}

function id(raw?: string) {
  const value = raw?.replaceAll("-", "").toLowerCase();
  if (!value || !/^[0-9a-f]{32}$/.test(value)) throw new Error();
  return value;
}

function matches(properties: Record<string, any>, totals: Totals) {
  return nutrients.every(k => properties[k]?.type === "number" && properties[k].number === (totals?.[k] ?? null));
}

function matchesDaily(properties: Record<string, any>, totals: Totals) {
  const text = properties["Meal summary"];
  return matches(properties, totals) && text?.type === "rich_text" && Array.isArray(text.rich_text)
    && getPlainTextFromRichText(text) === summary(totals);
}

// Use the data-source API only here. Never log URLs, request/response bodies or secrets.
async function notion(env: MealSyncEnv, path: string, method: string, body: unknown) {
  const response = await fetch("https://api.notion.com/v1/" + path, {
    method, redirect: "error", body: JSON.stringify(body),
    headers: {
      "Notion-Version": "2025-09-03",
      "Content-Type": "application/json",
      Authorization: "Bearer " + env.NOTION_TOKEN,
    },
  });
  if (!response.ok) throw new Error();
  return await response.json() as Record<string, any>;
}

async function uniquePage(env: MealSyncEnv, source: string, db: string, property: string, day: string) {
  const result = await notion(env, `data_sources/${source}/query`, "POST", {
    page_size: 2, filter: { property, date: { equals: day } },
  });
  if (result.has_more !== false || !Array.isArray(result.results) || result.results.length !== 1) return null;
  const [page] = result.results;
  const date = page.properties?.[property];
  if (page.archived || page.in_trash || id(page.parent.data_source_id) !== source || id(page.parent.database_id) !== db
      || date?.type !== "date" || date.date?.start !== day || date.date.end) return null;
  return { id: id(page.id), properties: page.properties };
}

const error = (status: number, code: string) => Response.json({ ok: false, error: code }, { status });

export async function syncMealPfc(request: Request, env: MealSyncEnv): Promise<Response> {
  if (request.method !== "POST") return error(405, "post_only");
  if (env.PFC_MODE !== "LIVE") return error(404, "disabled");
  const token = env.PFC_SYNC_TOKEN;
  if (!token || token.length < 32 || token === env.WORKERS_BEARER_TOKEN || token === env.NOTION_TOKEN
      || request.headers.get("authorization") !== "Bearer " + token) return error(401, "unauthorized");
  const body = await request.json().catch(() => null) as Record<string, unknown> | null;
  const { target_date: day, values, previous } = body ?? {};
  if (!validDay(day) || !isMealManaged(env, day) || !validTotals(values) || !validTotals(previous)
      || (values === null && previous === null)) return error(400, "invalid_meal_sync");

  try {
    const health = id(env.PFC_HEALTH_DATA_SOURCE_ID);
    const daily = id(env.PFC_DAILY_DATA_SOURCE_ID);
    const healthDB = id(env.HEALTH_DB_ID);
    const dailyDB = id(env.DAILY_LOG_DB_ID);
    if (!env.NOTION_TOKEN || new Set([health, daily, healthDB, dailyDB]).size !== 4) return error(503, "invalid_configuration");

    const input = await uniquePage(env, health, healthDB, "Date", day);
    if (!input || !matches(input.properties, values)) return error(409, "health_mismatch");
    const readDaily = () => uniquePage(env, daily, dailyDB, "Target Date", day);
    const output = await readDaily();
    if (!output) return error(409, "daily_missing_or_ambiguous");
    if (!matchesDaily(output.properties, values)) {
      if (!matchesDaily(output.properties, previous)) return error(409, "daily_conflict");
      const properties = Object.fromEntries(nutrients.map(k => [k, createNumberProperty(values?.[k])]));
      await notion(env, "pages/" + output.id, "PATCH", { properties: {
        ...properties,
        "Meal summary": values ? createRichTextProperty(summary(values)) : { rich_text: [] },
      } });
      const verified = await readDaily();
      if (!verified || verified.id !== output.id || !matchesDaily(verified.properties, values)) {
        return error(409, "daily_readback_mismatch");
      }
    }
    return Response.json({ ok: true, values });
  } catch {
    return error(503, "meal_sync_unconfirmed");
  }
}
