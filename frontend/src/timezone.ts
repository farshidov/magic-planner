/**
 * The account's time zone (Profile.timezone, default Asia/Tehran). The server computes today, due dates
 * and reminders in it; the client uses it to print instants (sessions, syncs) and in the zone picker.
 */
export const DEFAULT_TIME_ZONE = "Asia/Tehran";

let accountZone = DEFAULT_TIME_ZONE;

export function setAccountTimeZone(zone: string | null | undefined) {
  accountZone = isValidTimeZone(zone) ? zone : DEFAULT_TIME_ZONE;
}

export function accountTimeZone(): string {
  return accountZone;
}

export function isValidTimeZone(zone: string | null | undefined): zone is string {
  if (!zone) return false;
  try {
    new Intl.DateTimeFormat("en-US", { timeZone: zone });
    return true;
  } catch {
    return false;
  }
}

/** The phone's own zone, when the browser reports a usable one. */
export function deviceTimeZone(): string | null {
  try {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    return isValidTimeZone(zone) ? zone : null;
  } catch {
    return null;
  }
}

/** Print an instant (ISO string) in the account's zone, Persian digits. */
export function formatInstant(value: string | number | Date, options: Intl.DateTimeFormatOptions = { dateStyle: "medium", timeStyle: "short" }): string {
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  try {
    return new Intl.DateTimeFormat("fa-IR", { ...options, timeZone: accountZone }).format(date);
  } catch {
    return new Intl.DateTimeFormat("fa-IR", options).format(date);
  }
}

/** The account-zone calendar day (YYYY-MM-DD) an instant falls on. */
export function localIsoDay(value: string | number | Date): string {
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  try {
    return new Intl.DateTimeFormat("en-CA", { timeZone: accountZone, year: "numeric", month: "2-digit", day: "2-digit" }).format(date);
  } catch {
    return date.toISOString().slice(0, 10);
  }
}

/** Persian names for the zones people pick most; every other IANA zone is listed by its city. */
export const ZONE_NAMES_FA: Record<string, string> = {
  "Asia/Tehran": "تهران",
  "Asia/Dubai": "دبی",
  "Asia/Kabul": "کابل",
  "Asia/Dushanbe": "دوشنبه (تاجیکستان)",
  "Asia/Baku": "باکو",
  "Asia/Yerevan": "ایروان",
  "Asia/Tbilisi": "تفلیس",
  "Europe/Istanbul": "استانبول",
  "Asia/Baghdad": "بغداد",
  "Asia/Qatar": "دوحه",
  "Asia/Muscat": "مسقط",
  "Asia/Kuwait": "کویت",
  "Asia/Riyadh": "ریاض",
  "Asia/Karachi": "کراچی",
  "Asia/Kolkata": "دهلی",
  "Asia/Kuala_Lumpur": "کوالالامپور",
  "Asia/Shanghai": "پکن / شانگهای",
  "Asia/Tokyo": "توکیو",
  "Europe/Moscow": "مسکو",
  "Europe/London": "لندن",
  "Europe/Dublin": "دوبلین",
  "Europe/Paris": "پاریس",
  "Europe/Berlin": "برلین",
  "Europe/Amsterdam": "آمستردام",
  "Europe/Brussels": "بروکسل",
  "Europe/Vienna": "وین",
  "Europe/Zurich": "زوریخ",
  "Europe/Rome": "رم",
  "Europe/Madrid": "مادرید",
  "Europe/Stockholm": "استکهلم",
  "Europe/Oslo": "اسلو",
  "Europe/Copenhagen": "کپنهاگ",
  "Europe/Helsinki": "هلسینکی",
  "Europe/Athens": "آتن",
  "America/Toronto": "تورنتو",
  "America/Vancouver": "ونکوور",
  "America/New_York": "نیویورک",
  "America/Chicago": "شیکاگو",
  "America/Denver": "دنور",
  "America/Los_Angeles": "لس‌آنجلس",
  "America/Sao_Paulo": "سائوپائولو",
  "Australia/Sydney": "سیدنی",
  "Australia/Melbourne": "ملبورن",
  "Australia/Perth": "پرت",
  "Pacific/Auckland": "اوکلند",
  UTC: "UTC (زمان جهانی)",
};

/** Shown first when the search box is empty. */
export const POPULAR_ZONES = Object.keys(ZONE_NAMES_FA);

/** Every zone the browser knows (IANA), with the popular ones guaranteed. */
export function allTimeZones(): string[] {
  const supported = (Intl as unknown as { supportedValuesOf?: (key: string) => string[] }).supportedValuesOf;
  let zones: string[] = [];
  try { zones = supported ? supported("timeZone") : []; } catch { zones = []; }
  return Array.from(new Set([...POPULAR_ZONES, ...zones])).filter(isValidTimeZone);
}

/** «تهران» for known zones, else the city from the IANA id («Asia/Ho_Chi_Minh» → «Ho Chi Minh»). */
export function zoneLabel(zone: string): string {
  return ZONE_NAMES_FA[zone] || zone.split("/").pop()!.replace(/_/g, " ");
}

/** «UTC+۳:۳۰» for the zone at the given moment (respects daylight saving). */
export function zoneOffsetLabel(zone: string, at: Date = new Date()): string {
  try {
    const part = new Intl.DateTimeFormat("en-US", { timeZone: zone, timeZoneName: "longOffset" })
      .formatToParts(at).find((p) => p.type === "timeZoneName")?.value || "GMT";
    const offset = part.replace("GMT", "") || "+00:00";
    return `UTC${offset.replace(/^([+-])0(\d)/, "$1$2")}`.replace(/\d/g, (d) => "۰۱۲۳۴۵۶۷۸۹"[Number(d)]);
  } catch {
    return "";
  }
}

/** Wall clock in the zone, «۱۵:۳۵». */
export function zoneClock(zone: string, at: Date = new Date()): string {
  try {
    return new Intl.DateTimeFormat("fa-IR", { timeZone: zone, hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(at);
  } catch {
    return "";
  }
}

/** Search by Persian name, IANA id or city, ignoring case, spaces and underscores. */
export function searchTimeZones(query: string, zones: string[] = allTimeZones(), limit = 60): string[] {
  const norm = (text: string) => text.toLowerCase().replace(/[\s_\-‌/]+/g, "");
  const q = norm(query.trim());
  if (!q) return POPULAR_ZONES.filter((zone) => zones.includes(zone));
  return zones.filter((zone) => norm(zone).includes(q) || norm(zoneLabel(zone)).includes(q)).slice(0, limit);
}
