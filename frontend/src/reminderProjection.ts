import type { Reminder } from "./types";

/** Date-only Today rows are in-app attention, not an immediate OS alarm.
 * The server morning digest owns the closed-app date-only channel when enabled.
 */
export function shouldNotifyLocally(row: Reminder, options: { foregroundFallback?: boolean } = {}): boolean {
  return row.ready !== false && !row.quiet_suppressed && !hasServerDelivery(row)
    && !(row.kind === "due_today" && !row.remind_time && !options.foregroundFallback);
}

/** A work item appears once: its task row takes precedence over its reminder. */
export function reminderAttention(reminders: Reminder[], visibleIds: Iterable<string>): Reminder[] {
  const seen = new Set(visibleIds);
  return reminders.filter((row) => {
    const key = row.work_item_id || `${row.kind}:${row.fire_on}:${row.remind_time || ""}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

/** A server-owned delivery already covers this reminder on the active device. */
export function hasServerDelivery(reminder: Reminder): boolean {
  const status = reminder.server_delivery?.status;
  return status === "scheduled" || status === "sending" || status === "sent" || status === "unknown";
}
