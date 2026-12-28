export function mergeIngestSourceStatus(dataJson: string | undefined, previousJson: string): string | null {
  if (!dataJson) return null;
  let input: any;
  try { input = JSON.parse(dataJson); } catch { return null; }
  const health = input?.raw?.health;
  const hasHealth = ["ok", "failed", "no_data", "stale", "degraded"].includes(health?.status);
  const hasSources = input != null && Object.hasOwn(input, "source_status");
  if (!hasHealth && !hasSources) return null;
  let previous: Record<string, unknown> = {};
  try {
    const parsed = JSON.parse(previousJson || "{}");
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) previous = parsed;
  } catch { /* replace malformed status only */ }

  // Keep this ingest snapshot separate from the independently maintained daily statuses.
  if (hasSources) {
    const sources = input.source_status;
    const snapshot: Record<string, string> = {};
    for (const key of ["tasks", "health", "expenses", "workout"]) {
      const value = sources?.[key];
      const valid = ["missing", "unconfirmed", "failed", "partial", "stale"].includes(value)
        || (value === "observed" && (key !== "health" || health?.status === "ok"))
        || (value === "confirmed_zero" && key !== "health")
        || (value === "not_configured" && key === "workout");
      snapshot[key] = valid ? value : "unconfirmed";
    }
    previous.ingest_source_status = snapshot;
  }
  if (!hasHealth) return JSON.stringify(previous);
  const available: string[] = Array.isArray(health.available_fields)
    ? health.available_fields.filter((field: unknown) => typeof field === "string") : [];
  const failed = health.status === "failed";
  const missing = health.status === "no_data";
  const stale = health.status === "stale";
  const timestampSleep = health.payload?.health_quality?.source_availability?.sleep?.status === "observed";
  const statusFor = (prefixes: string[]) => failed ? "query_failed" : stale ? "stale"
    : prefixes.includes("sleep") && timestampSleep ? "observed" : missing ? "missing"
    : available.some((name) => prefixes.some((prefix) => name.startsWith(prefix))) ? "observed" : "missing";
  const state = (status: string) => ({ status, source: "health_ingest", reason: String(health.error_code || health.status) });
  return JSON.stringify({ ...previous,
    health: state(failed ? "query_failed" : missing ? "missing" : stale ? "stale" : "partial"),
    sleep: state(statusFor(["sleep", "in_bed", "rem", "deep"])),
    nutrition: state(statusFor(["kcal", "protein", "fat", "carb"])),
  });
}
