import type { Reminder, WorkItem } from "../types";
import { faDigits } from "../jalali";
import { reminderDisplay, reminderLabel } from "../reminderDisplay";
import { reminderAttention } from "../reminderProjection";

const labels: Record<string, string> = { due_today: "سررسید امروز", overdue: "عقب‌افتاده", kr_stale: "به‌روزرسانی معطل", inbox_rotting: "ورودی مانده", weekly_review: "مرور هفتگی" };
export function ReminderAttention({ reminders, visibleIds, items, onOpen }: {
  reminders: Reminder[]; visibleIds: string[]; items: WorkItem[]; onOpen: (item: WorkItem) => void;
}) {
  const rows = reminderAttention(reminders, visibleIds);
  if (!rows.length) return null;
  const byId = new Map(items.map((item) => [item.id, item]));
  return <section aria-label="توجه امروز" className="space-y-2 border-t border-border pt-3 text-ink">
    <h3 className="text-sm font-bold text-ink-secondary">توجه امروز</h3>
    {rows.map((row) => {
      const item = row.work_item_id ? byId.get(row.work_item_id) : undefined;
      const display = reminderDisplay({ remind_time: row.remind_time ?? null, snoozed_until: item?.snoozed_until });
      const content = <>
        <span className="block text-xs text-warning">{row.kind_label || labels[row.kind] || "یادآوری"}</span>
        <span className="block text-sm mt-1">{row.title}</span>
        {display && <span className="text-xs text-ink-muted">
          ساعت {faDigits(reminderLabel(display))}{!display.snoozed && row.ready === false ? "، هنوز وقتش نشده" : ""}
        </span>}
      </>;
      return item ? <button key={`${row.kind}:${row.work_item_id}:${row.fire_on}`} type="button" onClick={() => onOpen(item)} className="w-full rounded-xl bg-surface p-3 text-start">{content}</button> : <div key={`${row.kind}:${row.fire_on}`} className="rounded-xl bg-surface p-3">{content}</div>;
    })}
  </section>;
}
