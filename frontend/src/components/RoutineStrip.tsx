import { BellOff, Check, HelpCircle, PauseCircle, Repeat2, X } from "lucide-react";
import type { ReactNode } from "react";
import type { RoutineStrip as Strip, StripState, WorkItem } from "../types";
import { faDigits, isoToJalaliPretty } from "../jalali";
import { RECURRENCE_LABEL } from "../types";
import { reminderDisplay, reminderLabel } from "../reminderDisplay";
import { cn } from "../lib/utils";

const fa = (n: number) => new Intl.NumberFormat("fa-IR").format(n);

/** Shape + text for every day state; colour is never the only signal. */
const LOOK: Record<StripState, { label: string; cls: string; icon: ReactNode }> = {
  done: { label: "به‌موقع انجام شد", cls: "bg-good text-surface", icon: <Check className="h-3 w-3" /> },
  late_done: { label: "دیرتر انجام شد", cls: "bg-accent-soft text-accent ring-1 ring-inset ring-good", icon: <Check className="h-3 w-3" /> },
  missed: { label: "از دست رفت", cls: "bg-late-soft text-late", icon: <X className="h-3 w-3" /> },
  pending: { label: "امروز، هنوز باز", cls: "bg-accent-soft text-accent ring-[1.5px] ring-inset ring-accent", icon: <span className="text-[11px]">•</span> },
  paused: { label: "موقتاً متوقف", cls: "wg-paused text-ink", icon: <PauseCircle className="h-3 w-3 opacity-90" /> },
  stopped: { label: "تکرار پایان یافته", cls: "bg-track text-ink-muted", icon: <BellOff className="h-3 w-3" /> },
  unknown: { label: "نامعلوم", cls: "bg-track text-ink-muted", icon: <HelpCircle className="h-3 w-3" /> },
  future: { label: "پیش رو", cls: "bg-track/50", icon: null },
  none: { label: "نوبتی نداشت", cls: "bg-track/50", icon: null },
};

/** Fourteen local days, oldest on the right (RTL flow), one compact row per series. */
export function RoutineStripRow({ strip, item, onOpen }: { strip: Strip; item?: WorkItem; onOpen?: () => void }) {
  const reminder = item && item.routine_state !== "paused" ? reminderLabel(reminderDisplay(item)) : "";
  const missed = strip.days.filter((d) => d.state === "missed").length;
  const first = strip.days[0]?.date;
  const pct = strip.eligible ? Math.round((strip.on_time / strip.eligible) * 100) : null;
  return (
    <button type="button" onClick={onOpen} className="block w-full rounded-2xl border border-border bg-surface px-3.5 py-3 text-start hover:bg-surface-subtle">
      <span className="flex flex-wrap items-center justify-between gap-2">
        <strong className="flex min-w-0 items-center gap-1.5 text-sm font-bold text-ink">
          <Repeat2 className="h-4 w-4 shrink-0 text-accent" aria-hidden />
          <span className="truncate">{strip.title}</span>
        </strong>
        <small className="shrink-0 text-[11px] text-ink-muted tabular-nums">
          {strip.ended ? "تکرار پایان یافت" : pct == null ? "هنوز نوبتی نگذشته" : `${fa(strip.on_time)} از ${fa(strip.eligible)} به‌موقع${missed ? `، ${fa(missed)} از دست رفته` : ""}`}
        </small>
      </span>
      {item && !strip.ended && (
        <span className="mt-1 block text-xs leading-6 text-ink-secondary">
          {[RECURRENCE_LABEL[item.recurrence], item.due_on && faDigits(isoToJalaliPretty(item.due_on)),
            reminder && "ساعت " + faDigits(reminder), item.parent_title].filter(Boolean).join(" · ")}
          {item.routine_state === "paused" && <RoutineStateNote item={item} />}
        </span>
      )}
      <span className="my-2 grid grid-cols-[repeat(14,minmax(0,1fr))] gap-[3px]" role="list" aria-label={`${strip.title}، ۱۴ روز اخیر`}>
        {strip.days.map((d) => {
          const look = LOOK[d.state] ?? LOOK.none;
          return (
            <span
              key={d.date}
              role="listitem"
              aria-label={`${faDigits(isoToJalaliPretty(d.date))}: ${look.label}`}
              title={`${faDigits(isoToJalaliPretty(d.date))}: ${look.label}`}
              className={cn("grid aspect-[.86] place-items-center rounded-[5px]", look.cls)}
            >
              {look.icon}
            </span>
          );
        })}
      </span>
      <span className="flex justify-between text-[11px] text-ink-muted">
        <small>{first ? faDigits(isoToJalaliPretty(first)) : ""}</small>
        <small>امروز</small>
      </span>
    </button>
  );
}

export function RoutineStrips({ strips, items, onOpen }: { strips: Strip[]; items: WorkItem[]; onOpen: (item: WorkItem) => void }) {
  const active = items.filter((i) => (i.recurrence === "daily" || i.recurrence === "weekly")
    && (i.status === "in_progress" || i.status === "not_started") && i.routine_state !== "ended");
  const history = strips.filter((s) => s.ended);
  const byId = new Map(items.map((i) => [i.id, i]));
  const byItem = new Map(strips.filter((s) => !s.ended).map((s) => [s.item_id, s]));
  return (
    <section aria-label="برنامهٔ تکرار" className="mb-5 space-y-2">
      <div className="flex min-h-11 items-center justify-between">
        <h3 className="text-sm font-bold text-ink">در برنامه ({fa(active.length)})</h3>
        <small className="text-xs text-ink-muted">۱۴ روز اخیر</small>
      </div>
      {!active.length && <p className="rounded-xl bg-surface p-4 text-sm text-ink-secondary">هنوز کاری برای تکرار ندارید.</p>}
      {active.map((item) => {
        const strip = byItem.get(item.id);
        return strip ? <RoutineStripRow key={item.id} item={item} strip={strip} onOpen={() => onOpen(item)} />
          : <button key={item.id} type="button" className="block min-h-12 w-full rounded-xl bg-surface p-3 text-start text-sm text-ink"
              onClick={() => onOpen(item)}>{item.title} · {RECURRENCE_LABEL[item.recurrence]}</button>;
      })}
      {!!history.length && (
        <details className="space-y-2">
          <summary className="cursor-pointer py-3 text-sm text-ink-secondary">تکرارهای پایان‌یافته ({fa(history.length)})</summary>
          {history.map((strip) => {
            const item = byId.get(strip.item_id);
            return <RoutineStripRow key={strip.series_id} strip={strip} onOpen={item ? () => onOpen(item) : undefined} />;
          })}
        </details>
      )}
    </section>
  );
}

/** «تکرار پایان یافت» / «تکرار موقتاً متوقف است» with their own icon. */
export function RoutineStateNote({ item, className }: { item: WorkItem; className?: string }) {
  const ended = item.routine_state === "ended" || Boolean(item.recurrence_stop_reason);
  const paused = !ended && item.routine_state === "paused";
  if (!ended && !paused) return null;
  return (
    <span className={cn("inline-flex items-center gap-1 rounded-md bg-track px-1.5 py-0.5 text-[11px] font-semibold text-ink-muted", className)}>
      {ended ? <BellOff className="h-3 w-3" aria-hidden /> : <PauseCircle className="h-3 w-3" aria-hidden />}
      {ended ? "تکرار پایان یافت" : "تکرار موقتاً متوقف است"}
    </span>
  );
}
