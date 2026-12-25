export function formatInHomeTimezone(iso: string, timeZone?: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const options: Intl.DateTimeFormatOptions = {
    dateStyle: "medium",
    timeStyle: "short",
    ...(timeZone !== undefined && timeZone.trim() !== "" ? { timeZone } : {}),
  };
  return new Intl.DateTimeFormat(undefined, options).format(date);
}
