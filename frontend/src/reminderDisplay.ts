import { formatTimeHm } from "./jalali";
import { accountTimeZone } from "./timezone";
import type { WorkItem } from "./types";

/** "HH:MM" of an instant in the account's zone (24h, Latin digits; callers apply faDigits). */
export function instantHm(iso: string | null | undefined, zone: string = accountTimeZone()): string | null {
  if (!iso) return null;
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return null;
  try {
    return new Intl.DateTimeFormat("en-GB", { timeZone: zone, hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(at);
  } catch {
    return null;
  }
}

/**
 * The reminder hour a card should show. A pending snooze ("remind me again in 15 minutes")
 * wins over the item's own hour: after a snooze the card used to keep the old time.
 */
export function reminderDisplay(item: Pick<WorkItem, "remind_time"> & { snoozed_until?: string | null }, zone?: string): { time: string; snoozed: boolean } | null {
  const snoozed = instantHm(item.snoozed_until, zone);
  if (snoozed) return { time: snoozed, snoozed: true };
  const own = formatTimeHm(item.remind_time);
  return own ? { time: own, snoozed: false } : null;
}

/** Short label for chips: "۰۰:۵۳ · تعویق" or "۱۰:۳۰" (digits converted by the caller). */
export function reminderLabel(display: { time: string; snoozed: boolean } | null): string {
  if (!display) return "";
  return display.snoozed ? `${display.time} · تعویق` : display.time;
}
