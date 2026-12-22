import { accountTimeZone } from "./timezone";

/** Minutes since local midnight in the account's zone. */
export function minutesNow(zone: string = accountTimeZone(), at: Date = new Date()): number {
  try {
    const parts = new Intl.DateTimeFormat("en-GB", { timeZone: zone, hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).formatToParts(at);
    const hour = Number(parts.find((part) => part.type === "hour")?.value ?? 0);
    const minute = Number(parts.find((part) => part.type === "minute")?.value ?? 0);
    return hour * 60 + minute;
  } catch {
    return at.getHours() * 60 + at.getMinutes();
  }
}

export function hm(minutes: number): string {
  return `${String(Math.floor(minutes / 60)).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;
}

export function toMinutes(value: string | null | undefined): number | null {
  const match = value?.match(/^(\d{1,2}):(\d{2})/);
  return match ? Number(match[1]) * 60 + Number(match[2]) : null;
}

export interface TimeOption {
  label: string;
  value: string;
}

const RELATIVE = [
  { minutes: 15, label: "۱۵ دقیقه دیگر" },
  { minutes: 30, label: "۳۰ دقیقه دیگر" },
  { minutes: 60, label: "۱ ساعت دیگر" },
  { minutes: 180, label: "۳ ساعت دیگر" },
];

/** "In 15 minutes" style options, rounded up to the next 5 minutes; none past midnight. */
export function relativeOptions(now: number): TimeOption[] {
  return RELATIVE.flatMap(({ minutes, label }) => {
    const at = Math.ceil((now + minutes) / 5) * 5;
    return at < 24 * 60 ? [{ label, value: hm(at) }] : [];
  });
}

export const DAY_PARTS: TimeOption[] = [
  { label: "صبح", value: "08:00" },
  { label: "ظهر", value: "12:00" },
  { label: "عصر", value: "17:00" },
  { label: "شب", value: "21:00" },
];

/** A fresh picker starts at the next whole hour (not a fixed 18:00). */
export function defaultDraft(now: number): string {
  return hm(Math.min(23 * 60, (Math.floor(now / 60) + 1) * 60));
}

export const HOUR_CHOICES = Array.from({ length: 24 }, (_, hour) => String(hour).padStart(2, "0"));
export const MINUTE_CHOICES = Array.from({ length: 60 }, (_, step) => String(step).padStart(2, "0"));
