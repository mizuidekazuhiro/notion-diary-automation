import assert from "node:assert/strict";

import {
  aggregateStudyPages,
  handleStudyAnkiDaily,
  handleStudyReconcile,
  handleStudySession,
  parseAnkiDailyPayload,
  parseStudyDayStartHour,
  parseStudySessionPayload,
  resolveStudyTargetDate,
} from "./study_session";
import { resolveJstDayKey } from "../utils/date_utils";

assert.equal(parseStudyDayStartHour(undefined), 4);
assert.equal(parseStudyDayStartHour("0"), 0);
assert.throws(() => parseStudyDayStartHour("24"), /0 to 23/);

const session = parseStudySessionPayload({
  session_id: "windows-20260719-020000",
  started_at: "2026-07-19T02:00:00+09:00",
  ended_at: "2026-07-19T02:30:00+09:00",
});

assert.equal(session.durationMin, 30);
assert.equal(session.targetDate, "2026-07-18");
assert.equal(session.app, "Itojuku");
assert.equal(session.device, "Windows PC");
assert.equal(session.source, "shortcut");
assert.equal(
  resolveStudyTargetDate(Date.parse("2026-07-19T04:00:00+09:00"), 4),
  "2026-07-19",
);
assert.throws(
  () => parseStudySessionPayload({
    session_id: "bad",
    started_at: "2026-07-19T03:00:00+09:00",
    ended_at: "2026-07-19T02:00:00+09:00",
  }),
  /ended_at must be after started_at/,
);

const ankiDaily = parseAnkiDailyPayload({
  target_date: "2026-08-10",
  study_minutes: 90.17,
  study_sessions: 8,
  first_review_at: "2026-08-10T04:00:00+09:00",
  last_review_at: "2026-08-11T03:59:59+09:00",
  review_count: 137,
  max_time_review_count: 3,
  source: "anki_revlog",
});
assert.equal(ankiDaily.sessionId, "anki-revlog:2026-08-10");
assert.equal(ankiDaily.firstReviewAt, "2026-08-09T19:00:00.000Z");
assert.throws(
  () => parseAnkiDailyPayload({
    target_date: "2026-08-10",
    study_minutes: 1,
    study_sessions: 1,
    first_review_at: "2026-08-10T03:59:59+09:00",
    last_review_at: "2026-08-10T04:00:00+09:00",
    review_count: 1,
    max_time_review_count: 0,
  }),
  /04:00 JST study window/,
);
assert.deepEqual(parseAnkiDailyPayload({
  target_date: "2026-08-10",
  study_minutes: 0,
  study_sessions: 0,
  review_count: 0,
  max_time_review_count: 0,
}), {
  sessionId: "anki-revlog:2026-08-10",
  targetDate: "2026-08-10",
  studyMinutes: 0,
  studySessions: 0,
  firstReviewAt: null,
  lastReviewAt: null,
  reviewCount: 0,
  maxTimeReviewCount: 0,
  source: "anki_revlog",
});

function text(value: string) {
  return { rich_text: [{ plain_text: value }] };
}

function select(value: string) {
  return { select: { name: value } };
}

function page(input: {
  id: string;
  app: string;
  source: string;
  duration: number;
  end: string;
  sessionId?: string;
  sessionCount?: number;
  edited?: string;
}) {
  return {
    id: input.id,
    last_edited_time: input.edited ?? input.end,
    properties: {
      App: select(input.app),
      Source: select(input.source),
      "Session ID": text(input.sessionId ?? input.id),
      "Duration Min": { number: input.duration },
      "Session Count": { number: input.sessionCount ?? 0 },
      "End At": { date: { start: input.end } },
      "Target Date": { date: { start: "2026-08-10" } },
    },
  };
}

const legacyAnki = page({
  id: "legacy-anki",
  app: "Anki",
  source: "shortcut",
  duration: 20,
  end: "2026-08-10T08:00:00.000Z",
});
const pcAnki = page({
  id: "pc-anki",
  app: "Anki",
  source: "anki_revlog",
  sessionId: "anki-revlog:2026-08-10",
  duration: 90.17,
  sessionCount: 8,
  end: "2026-08-10T12:00:00.000Z",
});
const itojuku = page({
  id: "itojuku",
  app: "Itojuku",
  source: "shortcut",
  duration: 30,
  end: "2026-08-10T13:00:00.000Z",
});

assert.deepEqual(aggregateStudyPages([legacyAnki, pcAnki, itojuku]), {
  minutes: 120.17,
  sessions: 9,
  lastUsedAt: "2026-08-10T13:00:00.000Z",
  ankiRevlogAuthoritative: true,
  ankiAnswers: null,
  dataStatus: "observed",
});
assert.deepEqual(aggregateStudyPages([legacyAnki, itojuku]), {
  minutes: 50,
  sessions: 2,
  lastUsedAt: "2026-08-10T13:00:00.000Z",
  ankiRevlogAuthoritative: false,
  ankiAnswers: null,
  dataStatus: "observed",
});
// Review Count is present only on the selected authoritative Anki page.
const withReviews = (count: number) => ({
  ...pcAnki, properties: { ...pcAnki.properties, "Review Count": { number: count } },
});
assert.equal(aggregateStudyPages([legacyAnki, withReviews(137), itojuku]).ankiAnswers, 137);
assert.equal(aggregateStudyPages([withReviews(0)]).ankiAnswers, 0);
assert.equal(aggregateStudyPages([withReviews(-1)]).ankiAnswers, null);
assert.equal(aggregateStudyPages([withReviews(1.5)]).ankiAnswers, null);
assert.equal(aggregateStudyPages([legacyAnki]).ankiAnswers, null);
assert.equal(aggregateStudyPages([]).dataStatus, "missing");
assert.equal(aggregateStudyPages([{ ...pcAnki, properties: { ...pcAnki.properties, "Duration Min": { number: 0 }, "Session Count": { number: 0 } } }]).dataStatus, "confirmed_zero");
assert.equal(aggregateStudyPages([itojuku, itojuku]).minutes, 30);

const originalFetch = globalThis.fetch;
const unauthorizedResponse = await handleStudyAnkiDaily(new Request("https://worker.test/execute/api/study/anki-daily", {
  method: "POST",
  headers: { authorization: "Bearer wrong", "content-type": "application/json" },
  body: JSON.stringify({}),
}), { NOTION_TOKEN: "notion", DAILY_LOG_DB_ID: "daily", WORKERS_BEARER_TOKEN: "worker" });
assert.equal(unauthorizedResponse.status, 401);

let aggregateExists = false;
let createCount = 0;
let aggregateUpdateCount = 0;
let dailyUpdateCount = 0;
let indexLag = false;
let lastDailyPatch: any = null;
let newerIndexed = false;
let duplicateIndexed = false;
const ankiBlocks: any[] = [{ id: "notes", type: "paragraph", paragraph: text("既存のAnkiメモ") }];
let ankiBlockWrites = 0;
globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  const body = init?.body ? JSON.parse(String(init.body)) : {};
  if (url.endsWith("/databases/2ac8d44d07b4410b8f825906cab0c41e/query")) {
    if (body.filter?.property === "Session ID") {
      return Response.json({ results: aggregateExists ? [{ ...pcAnki, id: "pc-anki", url: "https://notion.test/pc-anki" }] : [], has_more: false });
    }
    const indexed = newerIndexed ? { ...pcAnki, last_edited_time: "2026-08-11T02:00:00Z", properties: {...pcAnki.properties, "Duration Min": {number:120}} } : pcAnki;
    return Response.json({ results: duplicateIndexed ? [indexed, pcAnki, itojuku] : indexLag && !newerIndexed ? [legacyAnki, itojuku] : [legacyAnki, indexed, itojuku], has_more: false });
  }
  if (url.endsWith("/databases/daily/query")) {
    return Response.json({ results: [{ id: "daily-page", last_edited_time: "2026-08-11T00:00:00.000Z", properties: { "Data Status JSON": {rich_text:[]} } }], has_more: false });
  }
  if (url.endsWith("/databases/missing-daily/query")) {
    return Response.json({ results: [], has_more: false });
  }
  if (url.endsWith("/pages") && init?.method === "POST") {
    aggregateExists = true;
    createCount += 1;
    return Response.json({ id: "pc-anki", url: "https://notion.test/pc-anki", last_edited_time:"2026-08-11T01:00:00Z" });
  }
  if (url.endsWith("/pages/pc-anki")) {
    aggregateUpdateCount += 1;
    return Response.json({ id: "pc-anki", url: "https://notion.test/pc-anki", last_edited_time:"2026-08-11T01:00:00Z" });
  }
  if (url.endsWith("/pages/daily-page")) {
    dailyUpdateCount += 1;
    lastDailyPatch = body;
    return Response.json({ id: "daily-page" });
  }
  if (url.endsWith("/blocks/pc-anki/children")) {
    if (init?.method === "PATCH") {
      ankiBlockWrites += 1;
      ankiBlocks.push({ ...body.children[0], id: "anki-note" });
    }
    return Response.json({ results: ankiBlocks, has_more: false });
  }
  if (url.endsWith("/blocks/anki-note") && init?.method === "PATCH") {
    ankiBlockWrites += 1;
    ankiBlocks[1].paragraph = body.paragraph;
    return Response.json(ankiBlocks[1]);
  }
  return Response.json({ error: "unexpected mock request", url, body }, { status: 500 });
};

const requestBody = {
  target_date: "2026-08-10",
  study_minutes: 90.17,
  study_sessions: 8,
  first_review_at: "2026-08-10T04:00:00+09:00",
  last_review_at: "2026-08-10T21:00:00+09:00",
  review_count: 137,
  max_time_review_count: 3,
};
const env = { NOTION_TOKEN: "notion", DAILY_LOG_DB_ID: "daily", WORKERS_BEARER_TOKEN: "worker" };
for (const expectedCreated of [true, false]) {
  indexLag = true;
  const response = await handleStudyAnkiDaily(new Request("https://worker.test/execute/api/study/anki-daily", {
    method: "POST",
    headers: { authorization: "Bearer worker", "content-type": "application/json" },
    body: JSON.stringify(requestBody),
  }), env);
  assert.equal(response.status, 200);
  const result = await response.json() as any;
  assert.equal(result.created, expectedCreated);
  assert.equal(result.daily_totals.study_minutes, 120.17);
  assert.equal(result.daily_totals.study_sessions, 9);
  assert.equal(result.daily_totals.anki_revlog_authoritative, true);
  assert.equal(lastDailyPatch.properties["Study Minutes"].number, 120.17);
  assert.equal(JSON.parse(lastDailyPatch.properties["Data Status JSON"].rich_text[0].text.content).study.status, "observed");
}
indexLag = false;
newerIndexed = true;
const newerResponse = await handleStudyAnkiDaily(new Request("https://worker.test/execute/api/study/anki-daily", {
  method:"POST",headers:{authorization:"Bearer worker","content-type":"application/json"},body:JSON.stringify(requestBody),
}), env);
assert.equal((await newerResponse.json() as any).daily_totals.study_minutes,150);
const crossedDate = await handleStudySession(new Request("https://worker.test/execute/api/study/session", {
  method:"POST",headers:{authorization:"Bearer worker","content-type":"application/json"},body:JSON.stringify({
    session_id:"anki-revlog:2026-08-10",started_at:"2026-08-11T10:00:00+09:00",ended_at:"2026-08-11T10:30:00+09:00",app:"Anki",
  }),
}), env);
assert.equal(crossedDate.status,409);
assert.equal((await crossedDate.json() as any).error,"session_id_date_conflict");
duplicateIndexed = true;
const duplicateOrderResponse = await handleStudyReconcile(new Request("https://worker.test/execute/api/study/reconcile", {
  method:"POST",headers:{authorization:"Bearer worker","content-type":"application/json"},body:JSON.stringify({target_date:"2026-08-10"}),
}),env);
assert.equal((await duplicateOrderResponse.json() as any).daily_totals.study_minutes,150);
const missingDailyResponse = await handleStudyReconcile(new Request("https://worker.test/execute/api/study/reconcile", {
  method: "POST",
  headers: { authorization: "Bearer worker", "content-type": "application/json" },
  body: JSON.stringify({ target_date: "2026-08-10" }),
}), { NOTION_TOKEN: "notion", DAILY_LOG_DB_ID: "missing-daily", WORKERS_BEARER_TOKEN: "worker" });
assert.equal(missingDailyResponse.status, 200);
const missingDailyResult = await missingDailyResponse.json() as any;
assert.equal(missingDailyResult.daily_log_updated, false);
assert.equal(createCount, 1);
assert.equal(aggregateUpdateCount, 2);
assert.equal(dailyUpdateCount, 4);
assert.equal(ankiBlockWrites, 0);

const timedBody = {
  ...requestBody,
  study_sessions: 2,
  last_review_at: "2026-08-11T00:14:15+09:00",
  session_ranges: [
    { started_at: "2026-08-10T04:00:00+09:00", ended_at: "2026-08-10T04:21:00+09:00" },
    { started_at: "2026-08-11T00:13:56+09:00", ended_at: "2026-08-11T00:14:15+09:00" },
  ],
};
async function postAnkiRecord(body: object, dailyDb = "daily") {
  return handleStudyAnkiDaily(new Request("https://worker.test/execute/api/study/anki-daily", {
    method: "POST",
    headers: { authorization: "Bearer worker", "content-type": "application/json" },
    body: JSON.stringify(body),
  }), { ...env, DAILY_LOG_DB_ID: dailyDb });
}
assert.equal((await postAnkiRecord({ ...timedBody, session_ranges: [] })).status, 400);
aggregateExists = false;
const recordWithoutDaily = await postAnkiRecord(timedBody, "missing-daily");
assert.equal(recordWithoutDaily.status, 200);
const recordWithoutDailyResult = await recordWithoutDaily.json() as any;
assert.equal(recordWithoutDailyResult.created, true);
assert.equal(recordWithoutDailyResult.daily_log_updated, false);
assert.equal(ankiBlockWrites, 1, "write the new Anki record body even if the diary page does not exist");
assert.equal((await postAnkiRecord(timedBody)).status, 200);
assert.equal(ankiBlockWrites, 1);
assert.equal(ankiBlocks.length, 2);
assert.equal(ankiBlocks[0].paragraph.rich_text[0].plain_text, "既存のAnkiメモ");
const entry = () => ankiBlocks[1].paragraph.rich_text.map((part: any) => part.text.content).join("");
assert.match(entry(), /1時間30分10秒/);
assert.match(entry(), /04:00〜04:21、翌00:13〜00:14/);
assert.equal((await postAnkiRecord({ ...timedBody, study_minutes: 91 })).status, 200);
assert.equal(ankiBlockWrites, 2);
assert.equal(ankiBlocks.length, 2);
assert.match(entry(), /1時間31分0秒/);
globalThis.fetch = originalFetch;

console.log("study_session.test.ts: ok");
assert.equal(resolveJstDayKey("2026-08-11T04:59:59+09:00", 5), "2026-08-10");
assert.equal(resolveJstDayKey("2026-08-11T05:00:00+09:00", 5), "2026-08-11");
assert.equal(resolveJstDayKey("2026-08-11T05:00:01+09:00", 5), "2026-08-11");
