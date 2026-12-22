import { useState } from "react";
import { ReminderAttention } from "./ReminderAttention";
import type { Reminder } from "../types";
import type { ReactNode } from "react";
import {
  CheckCircle2,
  ChevronLeft,
  AlertCircle,
  Target,
} from "lucide-react";
import { OKR_LABEL, type WorkItem } from "../types";
import { cn } from "../lib/utils";
import { faDigits, formatTimeHm } from "../jalali";
import { reminderDisplay, reminderLabel } from "../reminderDisplay";
import { FLAG_LOOK, LookIcon, STATUS_LOOK } from "../statusStyle";
import { MetaChip } from "./MetaChip";
import { TodaySummaryCard } from "./TodaySummaryCard";
import type { TodaySummary } from "../types";

interface Props {
  items: WorkItem[];
  reminders?: Reminder[];
  allItems?: WorkItem[];
  onHierarchy?: () => void;
  emptyCopy: string;
  jalaliToday: string;
  todayIso: string;
  highlightId?: string | null;
  onDone: (id: string) => Promise<void>;
  onOpen: (item: WorkItem) => void;
  onDefer: (id: string) => void;
  onRollover?: (ids: string[]) => void;
  onArchive: () => void;
  onGoCalendar?: () => void;
  onWeeklyReview?: () => void;
  offlineQueue?: ReactNode;
  planningMode?: boolean;
  planning?: ReactNode;
  assistantAction?: ReactNode;
  /** Server-owned counts (one definition with Calendar and the weekly review). */
  summary?: TodaySummary | null;
  onOpenDoneToday?: () => void;
}

const faCount = (n: number) => new Intl.NumberFormat("fa-IR").format(n);

function parseIsoUTC(iso: string): number {
  const [y, m, d] = iso.split("-").map(Number);
  return Date.UTC(y, (m || 1) - 1, d || 1);
}

/** Badges mark the exception: overdue, a stale KR, or an explicit pin. */
function reasonBadge(item: WorkItem, todayIso: string): { text: string; tone: "warn" | "info" } | null {
  if (item.user_pin_rank != null) return { text: "پین شده", tone: "info" };
  const due = item.due_on;
  if (due && todayIso && due < todayIso) {
    // A routine's past turn is named by its date; a one-off by how late it is.
    if (item.recurrence && item.recurrence !== "none" && item.jalali_due?.pretty) {
      return { text: `نوبت جامانده از ${faDigits(item.jalali_due.pretty)}`, tone: "warn" };
    }
    const days = Math.max(1, Math.round((parseIsoUTC(todayIso) - parseIsoUTC(due)) / 86400000));
    return { text: `${faDigits(String(days))} روز دیرکرد`, tone: "warn" };
  }
  if (item.today_kind === "update_current") return { text: "به‌روزرسانی معطل", tone: "warn" };
  if (item.planned_on && item.planned_on < todayIso) return { text: "برنامهٔ انجام عقب افتاده", tone: "info" };
  return null;
}

export function TodayView({
  items,
  reminders = [],
  allItems = [],
  onHierarchy,
  emptyCopy,
  jalaliToday,
  todayIso,
  highlightId,
  onDone,
  onOpen,
  onDefer,
  onRollover,
  onArchive,
  onGoCalendar,
  onWeeklyReview,
  offlineQueue,
  planningMode = false,
  planning,
  assistantAction,
  summary,
  onOpenDoneToday,
}: Props) {
  const empty = items.length === 0;
  const titleById = new Map(allItems.map((row) => [row.id, row.title]));
  const isException = (item: WorkItem) =>
    item.today_kind === "update_current" || Boolean(item.due_on && todayIso && item.due_on < todayIso);
  const actions = items.filter((item) => !isException(item));
  const exceptions = items.filter(isException);
  const overdue = exceptions.filter((item) => item.today_kind !== "update_current");
  const prompts = exceptions.filter((item) => item.today_kind === "update_current");
  const overdueIds = overdue.map((item) => item.id);

  // Completed today by completion instant (server count); never by due date.
  const doneTodayCount = summary?.done ?? 0;
  const rowProps = (item: WorkItem) => ({
    item,
    todayIso,
    highlight: item.id === highlightId,
    parentTitle: item.parent_id ? (titleById.get(item.parent_id) ?? item.parent_title ?? undefined) : undefined,
    onDone,
    onOpen,
    onDefer,
  });

  return (
    <div className="flex flex-col h-full overflow-hidden min-w-0 bg-canvas">
      {/* Top Header: just the day and what is left */}
      <div className="flex items-end justify-between gap-3 border-b border-border bg-surface px-4 py-3 shrink-0 shadow-xs">
        <div className="min-w-0">
          <h1 className="text-xl font-bold text-ink tracking-tight">امروز</h1>
          <p className="text-xs text-ink-muted mt-0.5 font-medium">{faDigits(jalaliToday)}</p>
        </div>
        <div className="flex flex-col items-end gap-1 text-xs text-ink-muted">
          {/* The summary card carries the counts once it has loaded. */}
          {!summary && (
            <span className="tabular-nums font-medium">
              {faCount(actions.length)} کار مانده{doneTodayCount > 0 ? `، ${faCount(doneTodayCount)} انجام شد` : ""}
            </span>
          )}
          {onWeeklyReview && (
            <button type="button" onClick={onWeeklyReview} className="text-xs text-accent font-semibold hover:underline">مرور هفته</button>
          )}
        </div>
      </div>

      {/* Main scrollable content */}
      <div className="flex-1 overflow-y-auto overflow-x-hidden p-4 pb-28 space-y-3 min-w-0">
        {offlineQueue}
        {summary && <TodaySummaryCard summary={summary} onOpenDone={onOpenDoneToday} />}
        {assistantAction}

        {planningMode ? (
          planning
        ) : empty ? (
          <div className="text-center p-8 bg-surface rounded-2xl border border-border shadow-xs space-y-3">
            <div className="w-12 h-12 mx-auto rounded-full bg-accent-soft flex items-center justify-center text-accent">
              <CheckCircle2 className="w-6 h-6" />
            </div>
            <div>
              <p className="text-ink font-semibold text-base">
                {emptyCopy || "هنوز کاری برای امروز ثبت نشده است."}
              </p>
              <p className="text-ink-muted text-xs mt-1.5">
                کار تازه را در کادر پایین بنویسید، یا از دستیار بخواهید روزتان را بچیند.
              </p>
            </div>
            {onHierarchy && (
              <button
                type="button"
                onClick={onHierarchy}
                aria-label="سلسله مراتب"
                className="min-h-[44px] px-4 rounded-xl bg-surface-subtle border border-border hover:bg-surface text-ink text-xs font-semibold transition-colors mt-2"
              >
                دیدن هدف‌ها
              </button>
            )}
          </div>
        ) : (
          <>
            {actions.map((item) => <Row key={item.id} {...rowProps(item)} />)}
          </>
        )}

        {/* Overdue work: the same rows (complete, open, later), tinted, with its own bulk move. */}
        {overdue.length > 0 && (
          <section aria-label="عقب‌افتاده" className="space-y-2 pt-2">
            <div className="flex min-h-11 items-center justify-between gap-2">
              <h2 className="flex items-center gap-2 text-sm font-bold text-late">
                <AlertCircle className="h-4 w-4" aria-hidden />
                عقب‌افتاده
                <span className="min-w-[22px] rounded-md bg-track px-1 text-center text-xs leading-[22px] text-ink tabular-nums">{faCount(overdue.length)}</span>
              </h2>
              {onRollover && (
                <button type="button" onClick={() => onRollover(overdueIds)} className="min-h-11 rounded-lg px-2.5 text-xs font-semibold text-accent hover:bg-accent-soft">
                  {overdueIds.length > 1 ? `انتقال ${faCount(overdueIds.length)} کار به امروز` : "انتقال به امروز"}
                </button>
              )}
            </div>
            {overdue.map((item) => <Row key={item.id} {...rowProps(item)} late />)}
          </section>
        )}

        {/* Key results waiting for a fresh number */}
        {prompts.length > 0 && (
          <section aria-label="نیاز به توجه" className="space-y-2 border-t border-border pt-4 mt-4">
            <span className="flex items-center gap-1.5 text-xs font-bold text-warning">
              <AlertCircle className="w-4 h-4" />
              نیاز به توجه
            </span>
            {prompts.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => onOpen(item)}
                className="min-h-[44px] w-full rounded-xl border border-warning/30 bg-warning-soft/40 p-3 text-right hover:bg-warning-soft transition-colors"
              >
                <span className="block text-sm font-semibold text-ink">{item.title}</span>
                <span className="text-xs text-warning font-medium mt-1 block">
                  عدد فعلی را به‌روز کنید · فعلی {item.metric_current ?? "۰"} از {item.metric_target ?? "—"} {item.metric_unit || ""}
                </span>
              </button>
            ))}
          </section>
        )}

        <ReminderAttention
          reminders={reminders}
          visibleIds={items.map((item) => item.id)}
          items={allItems}
          onOpen={onOpen}
        />
      </div>
    </div>
  );
}

function Row({
  item,
  todayIso,
  highlight,
  parentTitle,
  onDone,
  onOpen,
  onDefer,
  late = false,
}: {
  item: WorkItem;
  todayIso: string;
  late?: boolean;
  highlight?: boolean;
  parentTitle?: string;
  onDone: (id: string) => Promise<void>;
  onOpen: (item: WorkItem) => void;
  onDefer: (id: string) => void;
}) {
  const reason = reasonBadge(item, todayIso);
  const levelLabel = item.is_project && item.okr_level === "initiative"
    ? "پروژه"
    : item.okr_level ? OKR_LABEL[item.okr_level] : "کار";
  const isDone = item.status === "done";
  const remind = reminderDisplay(item);
  const dateLabel = [item.due_on !== todayIso ? item.jalali_due?.pretty : "", reminderLabel(remind)].filter(Boolean).join(" · ");
  // A heading line (level, another day, reminder hour or a reason) sits above a faint divider; the title is indented under it.
  const hasHeading = Boolean((item.okr_level && item.okr_level !== "task") || dateLabel || reason);
  // Short exit before the row leaves the list (CSS only; the animation library cost a quarter of the bundle).
  const [leaving, setLeaving] = useState(false);
  const finish = () => {
    if (leaving) return;
    setLeaving(true);
    window.setTimeout(() => { void onDone(item.id).finally(() => setLeaving(false)); }, 180);
  };

  return (
    <div
      className={cn(
        "wg-row-in bg-surface border rounded-2xl p-3.5 transition-[colors,opacity,transform] duration-200 shadow-xs group",
        leaving && "scale-[0.97] opacity-0",
        highlight ? "border-accent ring-2 ring-accent/30" : "border-border hover:border-border-strong",
        late && !highlight && "border-late/25 bg-[color-mix(in_srgb,var(--color-late-soft)_55%,var(--color-surface))]",
        isDone && "bg-surface-subtle/70 opacity-75"
      )}
    >
      <div className="flex items-start gap-2.5 min-w-0">
        {item.today_kind === "update_current" ? (
          <button
            type="button"
            onClick={() => onOpen(item)}
            aria-label={`به‌روزرسانی عدد: ${item.title}`}
            className="min-h-[44px] min-w-[44px] shrink-0 text-accent bg-accent-soft rounded-xl text-xs font-bold flex items-center justify-center hover:bg-accent hover:text-accent-ink transition-colors"
          >
            <Target className="w-4 h-4" />
          </button>
        ) : (
          <button
            type="button"
            onClick={finish}
            aria-label={isDone ? `بازگرداندن: ${item.title}` : `انجام شد: ${item.title}`}
            className="min-h-[44px] min-w-[44px] -my-1 -mr-1 flex items-center justify-center rounded-xl text-ink-muted hover:text-accent shrink-0 transition-colors"
          >
            {isDone ? (
              // Same icon and colour as «انجام شده» everywhere, at the size of the empty ring.
              <LookIcon look={STATUS_LOOK.done} size="lg" />
            ) : (
              <span
                className={cn(
                  "w-6 h-6 rounded-full border-2 transition-colors",
                  late
                    ? "border-late-dot group-hover:border-late"
                    : reason?.tone === "warn"
                    ? "border-warning/80 group-hover:border-warning"
                    : "border-border-strong group-hover:border-accent"
                )}
              />
            )}
          </button>
        )}

        <button
          type="button"
          onClick={() => onOpen(item)}
          aria-label={`${levelLabel}: ${item.title}`}
          className="flex-1 text-right min-w-0 py-0.5 focus-visible:rounded-lg"
        >
          {hasHeading && (
          <div className="flex gap-1.5 flex-wrap items-center border-b border-border/40 pb-1.5 mb-1.5">
            {item.okr_level && item.okr_level !== "task" && (
              <span className="text-[11px] font-semibold bg-accent-soft text-accent px-2 py-0.5 rounded-lg">
                {levelLabel}
              </span>
            )}
            {/* Today's own date is noise on the Today list; show only another day, the reminder hour and the parent. */}
            {item.due_on !== todayIso && item.jalali_due?.pretty && (
              <MetaChip kind={item.due_on && item.due_on < todayIso ? "late" : "date"}>{faDigits(item.jalali_due.pretty)}</MetaChip>
            )}
            {remind && <MetaChip kind="time">{faDigits(reminderLabel(remind))}</MetaChip>}
            {reason && (
              <span
                className={cn(
                  "text-[11px] font-semibold px-2 py-0.5 rounded-lg",
                  late
                    ? "bg-late-soft text-late"
                    : reason.tone === "warn"
                    ? "bg-warning-soft text-warning"
                    : "bg-accent-soft text-accent"
                )}
              >
                {reason.text}
              </span>
            )}
          </div>
          )}
          {((item.importance ?? 1) >= 3 || (item.urgency ?? 1) >= 3) && (
            <span className="float-left ms-1 mt-0.5 flex gap-1" aria-label={[(item.importance ?? 1) >= 3 ? "مهم" : "", (item.urgency ?? 1) >= 3 ? "فوری" : ""].filter(Boolean).join(" و ")}>
              {(item.importance ?? 1) >= 3 && <LookIcon look={FLAG_LOOK.important} size="sm" />}
              {(item.urgency ?? 1) >= 3 && <LookIcon look={FLAG_LOOK.urgent} size="sm" />}
            </span>
          )}
          <h4
            className={cn(
              "font-medium text-sm leading-snug break-words",
              hasHeading && "ps-3",
              isDone ? "line-through text-ink-muted" : "text-ink"
            )}
          >
            {item.title}
          </h4>
          {parentTitle && (
            <div className={cn("mt-1.5", hasHeading && "ps-3")}>
              <MetaChip kind="parent" className="max-w-[90%]">{parentTitle}</MetaChip>
            </div>
          )}
          {item.today_kind === "update_current" && (
            <p className="text-xs text-ink-secondary mt-1">
              فعلی: {item.metric_current ?? "—"} از {item.metric_target ?? "—"} {item.metric_unit || ""}
            </p>
          )}
        </button>

        {item.today_kind !== "update_current" && (
          <button
            type="button"
            onClick={() => onDefer(item.id)}
            aria-label={`معطل کردن به فردا: ${item.title}`}
            className="min-h-[44px] px-2.5 shrink-0 text-xs font-medium text-ink-secondary hover:text-ink hover:bg-surface-subtle rounded-xl flex items-center justify-center gap-0.5 transition-colors"
          >
            <span>بعداً</span>
            <ChevronLeft className="w-3.5 h-3.5" />
          </button>
        )}
      </div>

    </div>
  );
}
