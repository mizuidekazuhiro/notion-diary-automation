import assert from "node:assert/strict";
import { buildCanonicalDailyLogTitle, buildDuplicateMergePatch, chooseCanonicalDailyLogPage, extractDailyLogDateFromTitle, isPageMatchedByDateOrTitle, normalizeDailyLogTitle, toNotionUpdateProperty } from "./daily_log_resolver";

assert.equal(extractDailyLogDateFromTitle("Daily Log｜2026-05-07"), "2026-05-07");
assert.equal(extractDailyLogDateFromTitle("Daily Log | 2026-05-07"), "2026-05-07");
assert.equal(extractDailyLogDateFromTitle("Daily Log ❘ 2026-05-07"), "2026-05-07");
assert.equal(extractDailyLogDateFromTitle("Daily Log 2026-05-07"), "2026-05-07");
assert.equal(extractDailyLogDateFromTitle("Daily Log｜ 2026-05-07"), "2026-05-07");
assert.equal(buildCanonicalDailyLogTitle("2026-05-07"), "Daily Log｜2026-05-07");
assert.equal(normalizeDailyLogTitle("Daily Log | 2026-05-07"), "Daily Log｜2026-05-07");
assert.equal(normalizeDailyLogTitle("Daily Log ❘ 2026-05-07"), "Daily Log｜2026-05-07");
const staleTitle = { id: "old-title", properties: {
  Name: { title: [{ plain_text: "Daily Log｜2022-02-22" }] },
  Date: { date: { start: "2026-02-22" } },
  "Target Date": { date: { start: "2026-02-22" } },
} };
assert.equal(isPageMatchedByDateOrTitle(staleTitle, "2022-02-22"), false);
assert.equal(isPageMatchedByDateOrTitle(staleTitle, "2026-02-22"), true);
assert.equal(isPageMatchedByDateOrTitle({
  id: "title-only", properties: { Name: { title: [{ plain_text: "Daily Log｜2026-02-22" }] } },
}, "2026-02-22"), true);

const pageA: any = { id: "359dec27-c9aa-819d-adf0-eb09fa03f36d", properties: { Date: { date: { start: "2026-05-07" } }, "Target Date": { date: { start: "2026-05-07" } }, Diary: { rich_text: [{ plain_text: "diary" }] }, "Today advice": { rich_text: [{ plain_text: "advice" }] }, Weather: { rich_text: [{ plain_text: "weather" }] }, "Location summary (GPT)": { rich_text: [] }, "Meal Photos": { files: [] } } };
const pageB: any = { id: "359dec27-c9aa-8157-af19-cb259a0a1b4e", properties: { "Target Date": { date: { start: "2026-05-07" } }, "Location summary (GPT)": { rich_text: [{ plain_text: "loc" }] }, "Meal Photos": { files: [{ name: "a", external: { url: "https://dropbox.com/s/1.jpg?dl=0" } }, { name: "b", external: { url: "https://dropbox.com/s/1.jpg?raw=1" } }] }, Mood: { select: { name: "Good" } }, Notes: { rich_text: [{ plain_text: "note" }] } } };

assert.equal(chooseCanonicalDailyLogPage([pageA, pageB], "2026-05-07")?.id, pageA.id);
const patch = buildDuplicateMergePatch(pageA, [pageB]);
assert.equal(patch.hasChanges, true);
assert.ok(patch.mergedFields.includes("Location summary (GPT)"));
assert.ok(patch.mergedFields.includes("Meal Photos"));
assert.ok(patch.mergedFields.includes("Mood"));
assert.ok(patch.mergedFields.includes("Notes"));
assert.equal((patch.properties["Meal Photos"].files ?? []).length, 1);
assert.equal(pageA.properties.Diary.rich_text[0].plain_text, "diary");
console.log("daily_log_resolver.test.ts: ok");

assert.deepEqual(toNotionUpdateProperty({ id:"x", type:"rich_text", rich_text:[{plain_text:"a"}] }), { rich_text:[{plain_text:"a"}] });
assert.deepEqual(toNotionUpdateProperty({ id:"x", type:"select", select:{name:"Good"} }), { select:{name:"Good"} });
assert.equal(toNotionUpdateProperty({ id:"x", type:"formula", formula:{} }), null);

(() => {
  const canonical: any = {
    id: "c",
    properties: { "Meal Photos": { files: [{ name: "c1", external: { url: "https://example.com/c1.jpg" } }] } },
  };
  const duplicateEmpty: any = { id: "d", properties: { "Meal Photos": { files: [] } } };
  const keepPatch = buildDuplicateMergePatch(canonical, [duplicateEmpty]);
  assert.equal("Meal Photos" in keepPatch.properties, false);

  const duplicateWithPhoto: any = {
    id: "d2",
    properties: { "Meal Photos": { files: [{ name: "d1", external: { url: "https://example.com/d1.jpg" } }] } },
  };
  const mergePatch = buildDuplicateMergePatch(canonical, [duplicateWithPhoto]);
  assert.equal("Meal Photos" in mergePatch.properties, true);
  assert.equal(mergePatch.properties["Meal Photos"].files.length, 2);
})();
