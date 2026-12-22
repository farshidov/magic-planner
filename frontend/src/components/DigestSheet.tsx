/**
 * What a tap on «مرور صبح» or «جمع‌بندی شب» opens.
 *
 * The notification used to open the app and do nothing: the text was all there was. Now the
 * morning tap asks "which first?" with the day's open work, and the night tap closes the day:
 * each open item is done or moves to tomorrow, one by one or all at once.
 */
import { useMemo, useState } from "react";
import { ArrowLeftCircle, CalendarClock, Check, Moon, Sun } from "lucide-react";
import type { WorkItem } from "../types";
import { faDigits, formatTimeHm } from "../jalali";
import { MetaChip } from "./MetaChip";
import { Sheet } from "./Sheet";
import type { DigestKind } from "../pushOpen";

const OPEN = new Set(["not_started", "in_progress"]);
const MORNING_LIMIT = 5;

export function digestRows(kind: DigestKind, items: WorkItem[], todayIso: string): WorkItem[] {
  const open = items.filter((item) => OPEN.has(item.status) && item.today_kind !== "update_current");
  if (kind === "morning") return open.slice(0, MORNING_LIMIT);
  // Night: only what is actually due by today; tomorrow's own work is not today's leftover.
  return open.filter((item) => !item.due_on || !todayIso || item.due_on <= todayIso);
}

export function DigestSheet({
  kind,
  items,
  todayIso,
  jalaliToday,
  onClose,
  onOpen,
  onDone,
  onDefer,
  onDeferAll,
}: {
  kind: DigestKind;
  items: WorkItem[];
  todayIso: string;
  jalaliToday: string;
  onClose: () => void;
  onOpen: (item: WorkItem) => void;
  onDone: (item: WorkItem) => void;
  onDefer: (item: WorkItem) => void;
  onDeferAll: (items: WorkItem[]) => void;
}) {
  const [handled, setHandled] = useState<Record<string, "done" | "tomorrow">>({});
  const rows = useMemo(() => digestRows(kind, items, todayIso), [kind, items, todayIso]);
  const left = rows.filter((row) => !handled[row.id]);
  const morning = kind === "morning";
  const title = morning ? "مرور صبح" : "جمع‌بندی شب";
  const subtitle = jalaliToday ? faDigits(jalaliToday) : undefined;

  const mark = (item: WorkItem, how: "done" | "tomorrow") => {
    setHandled((prev) => ({ ...prev, [item.id]: how }));
    if (how === "done") onDone(item);
    else onDefer(item);
  };

  const lead = rows.length === 0
    ? morning ? "امروز کار بازی ندارید. روز خوبی بسازید." : "چیزی از امروز باز نمانده. فردا با برنامه شروع می‌کنید."
    : left.length === 0
      ? morning ? "همه را مرتب کردید. حالا سراغ اولی بروید." : "روز بسته شد. فردا با برنامه شروع می‌کنید."
      : morning
        ? `امروز ${faDigits(String(left.length))} کار باز دارید. با کدام شروع می‌کنید؟`
        : `${faDigits(String(left.length))} کار امروز باز مانده. هر کدام انجام شد یا برود برای فردا؟`;

  return (
    <Sheet
      open
      onClose={onClose}
      title={title}
      subtitle={subtitle}
      zIndexClass="z-[65]"
      testId="digest-sheet"
      footer={(
        <div className="flex gap-2" dir="rtl">
          {!morning && left.length > 1 && (
            <button
              type="button"
              onClick={() => {
                const pending = left;
                setHandled((prev) => ({ ...prev, ...Object.fromEntries(pending.map((row) => [row.id, "tomorrow" as const])) }));
                onDeferAll(pending);
              }}
              className="min-h-[48px] flex-1 rounded-2xl bg-ink text-sm font-bold text-surface"
            >
              همه برای فردا
            </button>
          )}
          <button
            type="button"
            onClick={onClose}
            className="min-h-[48px] flex-1 rounded-2xl border border-border bg-surface text-sm font-semibold text-ink"
          >
            {morning ? "رفتن به امروز" : "بستن"}
          </button>
        </div>
      )}
    >
      <div className="space-y-3" dir="rtl">
        <div className="flex items-start gap-2">
          {morning
            ? <Sun className="mt-1 h-5 w-5 shrink-0 text-warning" aria-hidden />
            : <Moon className="mt-1 h-5 w-5 shrink-0 text-key-result" aria-hidden />}
          <p className="text-sm leading-7 text-ink" role="status">{lead}</p>
        </div>
        <ul className="space-y-2">
          {rows.map((item, index) => {
            const how = handled[item.id];
            const late = Boolean(item.due_on && todayIso && item.due_on < todayIso);
            const time = formatTimeHm(item.remind_time);
            // Today's own date says nothing here; a late or other day does.
            const showDate = Boolean(item.jalali_due?.pretty && item.due_on && item.due_on !== todayIso);
            return (
              <li
                key={item.id}
                data-testid="digest-row"
                className={`rounded-2xl border p-3 transition-opacity ${how ? "border-border/60 opacity-50" : "border-border bg-surface"}`}
              >
                <button
                  type="button"
                  onClick={() => onOpen(item)}
                  className="flex w-full items-start gap-2 text-right"
                  disabled={Boolean(how)}
                >
                  {morning && index === 0 && !how && <ArrowLeftCircle className="mt-1 h-4 w-4 shrink-0 text-accent" aria-label="پیشنهاد اول" />}
                  <span className={`min-w-0 flex-1 break-words text-sm font-bold leading-7 ${how === "done" ? "line-through" : ""}`}>{item.title}</span>
                </button>
                {(showDate || time) && !how && (
                  <div className="mt-1 flex flex-wrap gap-1.5">
                    {showDate && <MetaChip kind={late ? "late" : "date"}>{faDigits(item.jalali_due.pretty)}</MetaChip>}
                    {time && <MetaChip kind="time">{faDigits(time)}</MetaChip>}
                  </div>
                )}
                {how ? (
                  <p className="mt-1 text-xs font-semibold text-ink-secondary">{how === "done" ? "انجام شد" : "رفت برای فردا"}</p>
                ) : (
                  <div className="mt-2 grid grid-cols-2 gap-2">
                    <button
                      type="button"
                      onClick={() => mark(item, "done")}
                      className="flex min-h-[44px] items-center justify-center gap-1.5 rounded-xl border border-status-done/50 bg-status-done/10 text-xs font-bold text-ink"
                    >
                      <Check className="h-4 w-4" aria-hidden /> انجام شد
                    </button>
                    <button
                      type="button"
                      onClick={() => mark(item, "tomorrow")}
                      className="flex min-h-[44px] items-center justify-center gap-1.5 rounded-xl border border-border bg-surface text-xs font-semibold text-ink"
                    >
                      <CalendarClock className="h-4 w-4" aria-hidden /> فردا
                    </button>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      </div>
    </Sheet>
  );
}
