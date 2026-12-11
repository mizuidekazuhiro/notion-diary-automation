const TOKYO = "Asia/Tokyo";
const DAY_MS = 86_400_000;
const DAY = /^\d{4}-\d{2}-\d{2}$/;
const formatters = new Map<string, Intl.DateTimeFormat>();

function zonedParts(ms: number, zone: string): Record<string, string> {
  let formatter = formatters.get(zone);
  if (!formatter) {
    formatter = new Intl.DateTimeFormat("en-CA", {
      timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
    });
    formatters.set(zone, formatter);
  }
  return Object.fromEntries(formatter.formatToParts(ms).map(({ type, value }) => [type, value]));
}

export function shiftExpenseDay(day: string, offset: number): string {
  return new Date(Date.parse(day + "T00:00:00Z") + offset * DAY_MS).toISOString().slice(0, 10);
}

export function expenseDayAt(ms: number, startHour: number): string {
  const local = zonedParts(ms, TOKYO);
  const day = `${local.year}-${local.month}-${local.day}`;
  return Number(local.hour) < startHour ? shiftExpenseDay(day, -1) : day;
}

export function expenseDayStartHour(value: string | undefined): number {
  const raw = value ?? "5";
  const hour = Number(raw);
  if (!/^\d{1,2}$/.test(raw) || !Number.isInteger(hour) || hour > 23) {
    throw new Error("expense_day_start_hour_invalid");
  }
  return hour;
}

export function expenseBoundary(day: string, hour: number): string {
  return `${day}T${String(hour).padStart(2, "0")}:00:00+09:00`;
}

function parseTimed(value: string, zone: string): number {
  if (/(?:Z|[+-]\d{2}:?\d{2})$/i.test(value)) return Date.parse(value);
  // Notion can supply a named zone separately from the wall timestamp.
  const wall = Date.parse(value + "Z");
  if (!Number.isFinite(wall)) return Number.NaN;
  try {
    let candidate = wall;
    for (let attempt = 0; attempt < 3; attempt++) {
      const p = zonedParts(candidate, zone);
      const displayed = Date.parse(`${p.year}-${p.month}-${p.day}T${p.hour}:${p.minute}:${p.second}Z`);
      const difference = Math.floor(wall / 1000) * 1000 - displayed;
      if (!difference) return candidate;
      candidate += difference;
    }
  } catch (error) {
    if (!(error instanceof RangeError)) throw error;
  }
  return Number.NaN;
}

type ExpensePage = {
  created_time?: string;
  properties?: Record<string, { date?: { start?: string; time_zone?: string | null } | null }>;
};

export function resolveExpenseDate(
  page: ExpensePage, hour: number, dateProp = "Date", receivedProp = "Received At",
) {
  const date = page.properties?.[dateProp]?.date;
  const received = page.properties?.[receivedProp]?.date;
  const source = date?.start ? dateProp : received?.start ? receivedProp : "created_time";
  const selected = date?.start ? date : received?.start ? received : { start: page.created_time };
  const raw = selected.start;
  if (!raw) return null;
  const isDateOnly = DAY.test(raw);
  const ms = isDateOnly ? Date.parse(expenseBoundary(raw, hour)) : parseTimed(raw, selected.time_zone ?? TOKYO);
  if (!Number.isFinite(ms) || (isDateOnly && expenseDayAt(ms, 0) !== raw)) return null;
  if (source !== dateProp) {
    console.info("expense_date_fallback", { source, reason: source === receivedProp ? "date_missing" : "date_and_received_at_missing" });
  }
  return { day: isDateOnly ? raw : expenseDayAt(ms, hour), ms, source, dateOnly: isDateOnly };
}

export function expenseDateFilter(
  start: string, end: string, hour: number, dateProp = "Date", receivedProp = "Received At",
) {
  // Notion compares date-only values and timestamps in the same property. Query a
  // superset around both borders, then apply the exact Tokyo window to each row.
  const clauses: Record<string, unknown>[] = [];
  const missing: Record<string, unknown>[] = [];
  for (const property of [dateProp, receivedProp]) {
    if (!property) continue;
    clauses.push({ and: [...missing,
      { property, date: { on_or_after: shiftExpenseDay(start, -1) } },
      { property, date: { before: shiftExpenseDay(end, 1) } },
    ] });
    missing.push({ property, date: { is_empty: true } });
  }
  clauses.push({ and: [...missing,
    { timestamp: "created_time", created_time: { on_or_after: expenseBoundary(start, hour) } },
    { timestamp: "created_time", created_time: { before: expenseBoundary(end, hour) } },
  ] });
  return { or: clauses };
}
