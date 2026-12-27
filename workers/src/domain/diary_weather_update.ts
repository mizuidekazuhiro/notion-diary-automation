/** Partial diary updates must leave a previously stored weather summary intact. */
export function shouldWriteDiaryWeather(propertyType: unknown, resolved: unknown): boolean {
  return propertyType === "rich_text" && typeof resolved === "string" && resolved.trim().length > 0;
}
