import assert from "node:assert/strict";
import worker, { __test__ } from "./index";

const {
  buildHealthIngestQueryBody,
  buildLatestValidHealthQueryBody,
  buildDailyLogProperties,
  buildDailyLogUpsertProperties,
  getHealthPropertyNames,
  getMealPhotosFilesCount,
  buildDailyLogUpsertDiagnostics,
  sanitizeMealPhotosPatchProperties,
  buildHealthNutritionPatchProperties,
  parseStudyPayload,
  applyStudyUpdateProperties,
} = __test__;

(() => {
  const healthPropertyNames = getHealthPropertyNames({
    HEALTH_DATE_PROPERTY_NAME: "Date",
    HEALTH_SOURCE_PROPERTY_NAME: "Source",
    HEALTH_SOURCE_VALUE: "healthkit",
  } as any);
  const body = buildHealthIngestQueryBody("2026-06-24", healthPropertyNames);

  assert.deepEqual(body, {
    page_size: 5,
    filter: { property: "Date", date: { equals: "2026-06-24" } },
    sorts: [{ timestamp: "created_time", direction: "descending" }],
  });
  assert.equal(JSON.stringify(body).includes("Source"), false);
  assert.equal(JSON.stringify(body).includes("healthkit"), false);
})();

(() => {
  const schema = {
    Protein: { type: "number" },
    Fat: { type: "number" },
    Carb: { type: "number" },
    Kcal: { type: "number" },
    Weight: { type: "number" },
    "Meal summary": { type: "rich_text" },
  };
  const propertyNames = {
    protein: "Protein",
    fat: "Fat",
    carb: "Carb",
    kcal: "Kcal",
    weight: "Weight",
  } as any;
  const result = buildHealthNutritionPatchProperties({
    dailyLogProperties: schema,
    propertyNames,
    protein: null,
    fat: null,
    carb: null,
    kcal: null,
    weight: null,
  });

  assert.deepEqual(result.properties, {});
  assert.deepEqual(
    result.preservedEmptyFields.sort(),
    ["Protein", "Fat", "Carb", "Kcal", "Weight", "Meal summary"].sort(),
  );
})();

(() => {
  const schema = {
    Protein: { type: "number" },
    Fat: { type: "number" },
    Carb: { type: "number" },
    Kcal: { type: "number" },
    Weight: { type: "number" },
    "Meal summary": { type: "rich_text" },
  };
  const result = buildHealthNutritionPatchProperties({
    dailyLogProperties: schema,
    propertyNames: {
      protein: "Protein",
      fat: "Fat",
      carb: "Carb",
      kcal: "Kcal",
      weight: "Weight",
    } as any,
    protein: 80,
    fat: null,
    carb: null,
    kcal: 1500,
    weight: null,
  });

  assert.equal((result.properties.Protein as any).number, 80);
  assert.equal((result.properties.Kcal as any).number, 1500);
  assert.equal("Fat" in result.properties, false);
  assert.equal("Carb" in result.properties, false);
  assert.equal("Weight" in result.properties, false);
  assert.equal("Meal summary" in result.properties, true);
})();

(() => {
  const healthPropertyNames = getHealthPropertyNames({
    HEALTH_DATE_PROPERTY_NAME: "Date",
  } as any);
  const body = buildLatestValidHealthQueryBody("2026-08-10", healthPropertyNames);

  assert.deepEqual(body, {
    page_size: 50,
    filter: { property: "Date", date: { on_or_before: "2026-08-10" } },
    sorts: [{ property: "Date", direction: "descending" }],
  });
})();

(() => {
  const healthPropertyNames = getHealthPropertyNames({
    HEALTH_DATE_PROPERTY_NAME: "Date",
    HEALTH_SOURCE_PROPERTY_NAME: "Source",
  } as any);
  const body = buildHealthIngestQueryBody("2026-06-24", healthPropertyNames);
  const sourceName = "Mitsui_iPhone";
  const healthPage = {
    properties: {
      Date: { date: { start: "2026-06-24" } },
      Source: { select: { name: sourceName } },
      sleep_duration_min: { number: 297 },
    },
  };

  assert.deepEqual(body.filter, { property: "Date", date: { equals: "2026-06-24" } });
  assert.equal((healthPage.properties.Source as any).select.name, "Mitsui_iPhone");
  assert.equal((healthPage.properties.sleep_duration_min as any).number, 297);
})();

(() => {
  const schema = buildDailyLogProperties({} as any);
  const required = new Map(schema.map((item: { name: string; type: string }) => [item.name, item.type]));
  assert.equal(required.get("Mail Input Hash"), "rich_text");
  assert.equal(required.get("Mail Sent At"), "date");
  assert.equal(required.get("Mail Version"), "number");
  assert.equal(required.get("Study Minutes"), "number");
  assert.equal(required.get("Study Sessions"), "number");
  assert.equal(required.get("Study Last Used At"), "date");
  assert.equal(required.get("Mail Input Snapshot"), "rich_text");
})();

(() => {
  const parsed = parseStudyPayload({ study_minutes: 0, study_sessions: 0, study_last_used_at: "2026-05-10T09:00:00+09:00" });
  const updates: Record<string, unknown> = {};
  const schema = {
    "Study Minutes": { type: "number" },
    "Study Sessions": { type: "number" },
    "Study Last Used At": { type: "date" },
  };
  applyStudyUpdateProperties(updates as any, schema as any, parsed);
  assert.equal((updates["Study Minutes"] as any).number, 0);
  assert.equal((updates["Study Sessions"] as any).number, 0);
  assert.equal((updates["Study Last Used At"] as any).date.start, "2026-05-10T09:00:00+09:00");
})();

(() => {
  const properties = buildDailyLogUpsertProperties({
    title: "Daily Log｜2026-05-08",
    targetDate: "2026-05-08",
    summaryText: "summary",
    mailId: "25597151669",
    source: "automation",
  });
  assert.equal("Meal Photos" in properties, false);
  assert.equal(getMealPhotosFilesCount(properties), 0);
})();

(() => {
  const properties = buildDailyLogUpsertProperties({
    title: "Daily Log｜2026-05-08",
    targetDate: "2026-05-08",
    summaryText: "summary",
    mailId: "25597151669",
    source: "automation",
  });
  const diagnostics = buildDailyLogUpsertDiagnostics({
    targetDate: "2026-05-08",
    pageId: "page-override",
    canonicalPageId: "canonical-page",
    duplicateDetected: true,
    duplicateMergeCompleted: false,
    properties,
  });
  assert.equal(diagnostics.page_id_overrode_canonical, true);
  assert.equal(diagnostics.resolved_update_page_id, "page-override");
  assert.equal(diagnostics.patch_includes_meal_photos, false);
})();

(() => {
  const source = {
    "Meal Photos": { files: [] },
    "Activity Summary": { rich_text: [{ text: { content: "x" } }] },
  };
  const out = sanitizeMealPhotosPatchProperties(source as any);
  assert.equal(out.removedEmptyMealPhotos, true);
  assert.equal("Meal Photos" in out.sanitizedProperties, false);
  assert.equal("Meal Photos" in source, true);
})();

(() => {
  const source = {
    "Meal Photos": { files: [{ name: "a", external: { url: "https://example.com/a.jpg" } }] },
  };
  const out = sanitizeMealPhotosPatchProperties(source as any);
  assert.equal(out.removedEmptyMealPhotos, false);
  assert.equal("Meal Photos" in out.sanitizedProperties, true);
})();

(() => {
  const source = { "Activity Summary": { rich_text: [{ text: { content: "x" } }] } };
  const out = sanitizeMealPhotosPatchProperties(source as any);
  assert.equal(out.removedEmptyMealPhotos, false);
  assert.deepEqual(out.sanitizedProperties, source);
})();

const originalFetch = globalThis.fetch;
try {
  for (const available of [true, false]) {
    const databaseId = `diary-records-${available}`;
    const previous = { "活動要約（既存）": "元の活動要約", "運動の種目": "元の種目記録" };
    const evidence = JSON.stringify({ supplemental_records: previous });
    const patches: Record<string, any>[] = [];
    globalThis.fetch = async (url, init) => {
      if (String(url).endsWith("/query")) return Response.json({ results: [{ id: "diary-page", properties: {} }] });
      if (String(url).endsWith(`/databases/${databaseId}`)) {
        const properties: Record<string, unknown> = {
          "Diary Evidence JSON": { type: "rich_text" },
          "Diary Notification Sent": { type: "checkbox" },
          "Mail Input Hash": { type: "rich_text" },
          "Mail Sent At": { type: "date" },
        };
        if (available) properties["日記の補足記録"] = { type: "rich_text" };
        return Response.json({ properties });
      }
      assert.ok(String(url).endsWith("/pages/diary-page"));
      assert.equal(init?.method, "PATCH");
      patches.push(JSON.parse(String(init?.body)).properties);
      return Response.json({ id: "diary-page" });
    };
    const save = (fields: Record<string, unknown>) => worker.fetch(new Request("https://worker.test/execute/api/daily_log/generate_diary", {
      method: "POST",
      headers: { authorization: "Bearer worker", "Content-Type": "application/json" },
      body: JSON.stringify({ target_date: "2000-01-01", ...fields }),
    }), { WORKERS_BEARER_TOKEN: "worker", NOTION_TOKEN: "notion", DAILY_LOG_DB_ID: databaseId } as any);
    const response = await save({ diary: "本文", diary_evidence_json: evidence, diary_notification_sent: true });
    assert.equal(response.status, 200);
    assert.equal(patches.length, 1);
    assert.equal(patches[0].Diary.rich_text[0].text.content, "本文");
    assert.equal("Diary Notification Sent" in patches[0], false);
    assert.equal(patches[0]["Diary Evidence JSON"].rich_text[0].text.content, evidence);
    if (available) {
      assert.equal(patches[0]["日記の補足記録"].rich_text[0].text.content, "活動要約（既存）\n元の活動要約\n\n運動の種目\n元の種目記録");
    } else {
      assert.equal("日記の補足記録" in patches[0], false);
    }

    const mailSaved = await save({
      mail_input_hash: "sent-message-hash",
      mail_sent_at: "2000-01-02T12:00:00+09:00",
      diary_notification_sent: true,
    });
    assert.equal(mailSaved.status, 200);
    assert.equal(patches.length, 2);
    assert.deepEqual(patches[1]["Diary Notification Sent"], { checkbox: true });
    assert.equal(patches[1]["Mail Input Hash"].rich_text[0].text.content, "sent-message-hash");
  }
} finally {
  globalThis.fetch = originalFetch;
}

console.log("index.daily_log_upsert.test.ts: ok");
