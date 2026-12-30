// Pure projection of existing read results. Never fetch, write, infer grants or synthesize source rows.
type Page = Record<string, any>;
type Context = {health: Page[]; income: Page[]; healthOK: boolean; incomeOK: boolean;
  healthDate: string; expenseDate: string; expenseReceived: string; expenseHour: number;
  resolveDate: (page: Page, hour: number, date: string, received: string) => any};
export const QUALITY_SOURCE = "ac0e53ce44e12fa353626389eb19eebbb3235aa05b6bfff3dd3f9d086ff6c3b0";
function object(raw: unknown): Page {
  try { const x = typeof raw === 'string' ? JSON.parse(raw) : raw;
    return x && typeof x === 'object' && !Array.isArray(x) ? x : {}; } catch { return {}; }
}
function number(p: Page, names: string[]): number | null {
  const values = names.filter(k => Object.hasOwn(p,k)).map(k => p[k]?.number);
  if (values.length !== 1 || typeof values[0] !== 'number' || !Number.isFinite(values[0]) || values[0] < 0) return null;
  return values[0];
}
function text(property: any): string {
  return (property?.rich_text ?? []).map((x: any) => x.plain_text ?? x.text?.content ?? '').join('');
}
export function projectDailyQuality(target: string, page: Page, context: Context, observedAt: string) {
  const p = page.properties ?? {}, status = object(text(p['Data Status JSON']));
  const records: Page[] = [];
  const add = (source: string, metric: string, value: number | null, unit: string, complete: boolean,
    hour: number, resolution?: string) => records.push({source,producer_sha256:QUALITY_SOURCE,
      boundary_hour:hour,acquisition:'A',company_content:false,observed_at:observedAt,
      occurred_at:null,calendar_date:target,state:complete && value !== null ? 'COMPLETE':'UNCONFIRMED',
      metric,value,unit,id:`${page.id}:${source}:${metric}`,device_resolution:resolution ?? null});
  // Existing day totals are used only with that source's explicit status, never non-null alone.
  const observed = (key: string) => ['observed','confirmed_zero','ok'].includes(status[key]?.status)
    && (!status[key]?.data_date || status[key]?.data_date === target);
  const study = status.study ?? {};
  const studyHour = Number.isInteger(study.day_start_hour) ? study.day_start_hour : null;
  if (studyHour !== null && study.target_date === target) {
    add('study','study_minutes',number(p,['Study Minutes']), '分',observed('study'),studyHour);
    const reviews = study.anki_answers;
    add('study','anki_answers',Number.isInteger(reviews) && reviews >= 0 ? reviews : null,'回答',
      observed('study') && study.anki_authoritative === true,studyHour);
  }
  // A unique Health day page is necessary but is not proof that overlapping devices were merged.
  const health = context.health.filter(x => x.properties?.[context.healthDate]?.date?.start === target);
  const hp = health.length === 1 ? health[0].properties ?? {} : {};
  const resolution = object(text(hp['Data Status JSON'])).device_resolution;
  const merged = resolution === 'CANONICAL_MERGED';
  const healthHour = object(text(hp['Data Status JSON'])).day_start_hour;
  const healthBound = Number.isInteger(healthHour) && healthHour >= 0 && healthHour <= 23;
  if (healthBound) {
    for (const [metric,names,unit] of [
      ['steps',['Steps','steps'],'歩'],
      ['walk_distance_km',['Walking Distance Km','Walking Running Distance Km','walking_distance_km'],'km'],
      ['active_energy_kcal',['Active Energy Kcal','active_energy_kcal'],'kcal'],
      ['resting_energy_kcal',['Resting Energy Kcal','resting_energy_kcal'],'kcal'],
    ] as [string,string[],string][]) {
      const value = number(hp,names);
      add('health',metric,value,unit,context.healthOK && health.length === 1 && merged,healthHour,
          merged ? 'CANONICAL_MERGED':'UNVERIFIED');
    }
  }
  // Exact Date attribution; never turn notification/created time into a transaction timestamp.
  let income = 0, incomeOK = context.incomeOK;
  const seen = new Map<string,string>();
  for (const row of context.income) {
    const props = row.properties ?? {};
    if (row.archived || row.in_trash || props.FamilyCard?.checkbox === true) continue;
    const raw = props.Income?.number;
    if (raw === null || raw === undefined || raw === 0) continue;
    if (typeof raw !== 'number' || !Number.isSafeInteger(raw) || raw < 0) { incomeOK=false;continue; }
    const date = context.resolveDate(row,context.expenseHour,context.expenseDate,context.expenseReceived);
    if (!date || date.source !== context.expenseDate) { incomeOK=false;continue; }
    if (date.day !== target) continue;
    if (props.Currency?.select?.name && props.Currency.select.name !== 'JPY') { incomeOK=false;continue; }
    if (!row.id) { incomeOK=false;continue; }
    const value=JSON.stringify([raw,props[context.expenseDate]]);
    if (seen.has(row.id)) { if (seen.get(row.id)!==value) incomeOK=false;continue; }
    seen.set(row.id,value);income += raw;
  }
  if (!Number.isSafeInteger(income)) incomeOK=false;
  records.push({source:'money',producer_sha256:QUALITY_SOURCE,boundary_hour:context.expenseHour,
    acquisition:'A',company_content:false,observed_at:observedAt,occurred_at:null,calendar_date:target,
    state:incomeOK?'COMPLETE':'UNCONFIRMED',metric:'income',value:incomeOK?income:null,unit:'円',
    id:`${target}:income-total`,kind:'INCOME',currency:'JPY'});
  return {schema:'daily-quality-input-v1',target_date:target,records,grants:[],
    diagnostics:{health:!context.healthOK?'QUERY_FAILED':health.length!==1?'DAY_NOT_UNIQUE':!merged?'DEVICE_MERGE_UNVERIFIED':!healthBound?'BOUNDARY_UNVERIFIED':'SOURCE_CHECKED',
      study:studyHour===null || study.target_date!==target?'SOURCE_NOT_YET_PROJECTED':'SOURCE_CHECKED',
      income:incomeOK?'COMPLETE':'UNCONFIRMED'}};
}
