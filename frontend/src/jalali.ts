/** Gregorian ISO (YYYY-MM-DD) ↔ Jalali. Split ISO parts — never `new Date(iso)` (UTC midnight). */

/** Latin and Arabic-Indic digits → Persian (۰۱۲…), for dates and counts shown in Persian text. */
export function faDigits(text: string | null | undefined): string {
  return String(text ?? "").replace(/[0-9٠-٩]/g, (digit) => "۰۱۲۳۴۵۶۷۸۹"[digit.charCodeAt(0) >= 0x660 ? digit.charCodeAt(0) - 0x660 : Number(digit)]);
}

export const JALALI_MONTHS = [
  "فروردین",
  "اردیبهشت",
  "خرداد",
  "تیر",
  "مرداد",
  "شهریور",
  "مهر",
  "آبان",
  "آذر",
  "دی",
  "بهمن",
  "اسفند",
] as const;

export const JALALI_WEEK = ["ش", "ی", "د", "س", "چ", "پ", "ج"] as const;

function div(a: number, b: number) {
  return ~~(a / b);
}

export function gregorianToJalali(gy: number, gm: number, gd: number): [number, number, number] {
  const g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334];
  const gy2 = gm > 2 ? gy + 1 : gy;
  let days =
    355666 +
    365 * gy +
    div(gy2 + 3, 4) -
    div(gy2 + 99, 100) +
    div(gy2 + 399, 400) +
    gd +
    g_d_m[gm - 1];
  let jy = -1595 + 33 * div(days, 12053);
  days %= 12053;
  jy += 4 * div(days, 1461);
  days %= 1461;
  if (days > 365) {
    jy += div(days - 1, 365);
    days = (days - 1) % 365;
  }
  const jm = days < 186 ? 1 + div(days, 31) : 7 + div(days - 186, 30);
  const jd = 1 + (days < 186 ? days % 31 : (days - 186) % 30);
  return [jy, jm, jd];
}

export function jalaliToGregorian(jy: number, jm: number, jd: number): [number, number, number] {
  jy += 1595;
  let days =
    -355668 +
    365 * jy +
    div(jy, 33) * 8 +
    div((jy % 33) + 3, 4) +
    jd +
    (jm < 7 ? (jm - 1) * 31 : (jm - 7) * 30 + 186);
  let gy = 400 * div(days, 146097);
  days %= 146097;
  if (days > 36524) {
    gy += 100 * div(--days, 36524);
    days %= 36524;
    if (days >= 365) days++;
  }
  gy += 4 * div(days, 1461);
  days %= 1461;
  if (days > 365) {
    gy += div(days - 1, 365);
    days = (days - 1) % 365;
  }
  let gd = days + 1;
  const sal_a = [0, 31, (gy % 4 === 0 && gy % 100 !== 0) || gy % 400 === 0 ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  let gm = 0;
  for (gm = 1; gm <= 12 && gd > sal_a[gm]; gm++) gd -= sal_a[gm];
  return [gy, gm, gd];
}

export function parseIso(iso: string): { y: number; m: number; d: number } | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
  if (!m) return null;
  return { y: Number(m[1]), m: Number(m[2]), d: Number(m[3]) };
}

export function isoToJalaliPretty(iso: string | null | undefined): string {
  if (!iso) return "—";
  const p = parseIso(iso);
  if (!p) return iso;
  const [jy, jm, jd] = gregorianToJalali(p.y, p.m, p.d);
  return `${jd} ${JALALI_MONTHS[jm - 1]} ${jy}`;
}

export function jalaliToIso(jy: number, jm: number, jd: number): string {
  const [gy, gm, gd] = jalaliToGregorian(jy, jm, jd);
  return `${gy}-${String(gm).padStart(2, "0")}-${String(gd).padStart(2, "0")}`;
}

function jalaliLeap(jy: number): boolean {
  return [1, 5, 9, 13, 17, 22, 26, 30].includes(jy % 33);
}

export function daysInJalaliMonth(jy: number, jm: number): number {
  if (jm <= 6) return 31;
  if (jm <= 11) return 30;
  return jalaliLeap(jy) ? 30 : 29;
}

export function jalaliMonthCells(jy: number, jm: number): Array<{ day: number; gregorian: string } | null> {
  const firstG = jalaliToGregorian(jy, jm, 1);
  const first = new Date(firstG[0], firstG[1] - 1, firstG[2]);
  const satIndex = (first.getDay() + 1) % 7; // Sat=0
  const n = daysInJalaliMonth(jy, jm);
  const cells: Array<{ day: number; gregorian: string } | null> = Array(satIndex).fill(null);
  for (let day = 1; day <= n; day++) {
    cells.push({ day, gregorian: jalaliToIso(jy, jm, day) });
  }
  while (cells.length % 7) cells.push(null);
  return cells;
}

export function isoToJalaliTuple(iso: string): [number, number, number] | null {
  const p = parseIso(iso);
  if (!p) return null;
  return gregorianToJalali(p.y, p.m, p.d);
}

export function prettyIso(iso: string | null | undefined): string {
  if (!iso) return "";
  const t = isoToJalaliTuple(iso);
  if (!t) return iso;
  const [jy, jm, jd] = t;
  return `${jd} ${JALALI_MONTHS[jm - 1]} ${jy}`;
}

export function formatJalaliShort(iso: string | null | undefined): string {
  if (!iso) return "";
  const t = isoToJalaliTuple(iso);
  if (!t) return iso;
  const [, jm, jd] = t;
  return `${jd} ${JALALI_MONTHS[jm - 1]}`;
}


export function formatTimeHm(t: string | null | undefined): string | null {
  if (!t) return null;
  const m = /^(\d{1,2}):(\d{2})/.exec(t);
  if (!m) return t.slice(0, 5);
  return `${m[1].padStart(2, "0")}:${m[2]}`;
}

export function addDaysIso(iso: string, days: number): string {
  const p = parseIso(iso);
  if (!p) return iso;
  const dt = new Date(Date.UTC(p.y, p.m - 1, p.d));
  dt.setUTCDate(dt.getUTCDate() + days);
  return `${dt.getUTCFullYear()}-${String(dt.getUTCMonth() + 1).padStart(2, "0")}-${String(dt.getUTCDate()).padStart(2, "0")}`;
}

/** Friday of the current Jalali week (Sat–Fri). */
export function fridayThisWeekIso(iso: string): string {
  const p = parseIso(iso);
  if (!p) return iso;
  const dt = new Date(Date.UTC(p.y, p.m - 1, p.d));
  const satIndex = (dt.getUTCDay() + 1) % 7;
  const toFri = (6 - satIndex + 7) % 7;
  return addDaysIso(iso, toFri);
}
