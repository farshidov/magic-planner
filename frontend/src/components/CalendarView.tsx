import { useEffect, useRef, useState, type CSSProperties } from "react";
import { BellOff, CalendarClock, Check, CheckCheck, ChevronLeft, ChevronRight, Circle, Clock, PauseCircle } from "lucide-react";
import { api } from "../api";
import { cn } from "../lib/utils";
import { addDaysIso, faDigits, fridayThisWeekIso, isoToJalaliPretty, isoToJalaliTuple } from "../jalali";
import { reminderDisplay, reminderLabel } from "../reminderDisplay";
import { ReminderAttention } from "./ReminderAttention";
import type { DayStats, Reminder, WorkItem } from "../types";
import { formatInstant, localIsoDay } from "../timezone";
import { TimeSheet } from "./TimePickerSheet";

export type CalendarMode = "due" | "done";
const fa = (n: number) => new Intl.NumberFormat("fa-IR").format(n);

type Cell = NonNullable<Awaited<ReturnType<typeof api.calendar>>["cells"][number]>;

/** Deadline view numbers from the server's one counting path; old payloads fall back. */
function deadline(cell: Cell): { total: number; onTime: number; open: number; missed: number; stopped: number } {
  const raw: Partial<DayStats> | undefined = cell.stats;
  if (!raw) return { total: (cell.open_count || 0) + (cell.done_count || 0), onTime: cell.done_count || 0, open: cell.open_count || 0, missed: 0, stopped: 0 };
  const n = (k: keyof DayStats) => Number(raw[k]) || 0;
  return { total: n("on_time") + n("late") + n("open") + n("missed") + n("unknown"), onTime: n("on_time"), open: n("open"), missed: n("missed") + n("late"), stopped: n("stopped") };
}

function routineNote(item: WorkItem): string {
  if (item.routine_state === "ended" || item.recurrence_stop_reason) return "تکرار پایان یافت";
  if (item.routine_state === "paused") return "تکرار موقتاً متوقف است";
  return "";
}

const MONTHS = ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور", "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"];
const WEEK = ["ش", "ی", "د", "س", "چ", "پ", "ج"];

interface Props {
  reloadKey?: string;
  todayIso?: string;
  reminders?: Reminder[];
  items?: WorkItem[];
  onComplete?: (item: WorkItem) => Promise<void>;
  onOpen: (item: WorkItem) => void;
  onSelectDay: (gregorian: string, jalaliPretty: string) => void;
  /** Double-tap or hold a day: start typing a new task for that day. */
  onComposeDay?: (gregorian: string, jalaliPretty: string) => void;
  onSelectTime?: (hhmm: string | null) => void;
  remindTime?: string | null;
  onGoToday?: () => void;
  /** «سررسیدها» or «انجام‌شده‌ها»; App owns it so Today's summary can open the second. */
  mode?: CalendarMode;
  onModeChange?: (mode: CalendarMode) => void;
}

export function CalendarView({
  reloadKey,
  reminders = [],
  items = [],
  todayIso: fallbackToday,
  onOpen,
  onComplete,
  onSelectDay,
  onComposeDay,
  onSelectTime,
  remindTime,
  onGoToday,
  mode: controlledMode,
  onModeChange,
}: Props) {
  const [localMode, setLocalMode] = useState<CalendarMode>("due");
  const mode = controlledMode ?? localMode;
  const setMode = (next: CalendarMode) => { setLocalMode(next); onModeChange?.(next); };
  const [grid, setGrid] = useState<Awaited<ReturnType<typeof api.calendar>> | null>(null);
  const [failedLoad, setFailedLoad] = useState<{ year?: number; month?: number; selectIso?: string } | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [completing, setCompleting] = useState<string | null>(null);
  const [showTime, setShowTime] = useState(false);
  const current = useRef({ year: undefined as number | undefined, month: undefined as number | undefined, selected });
  current.current = { year: grid?.year, month: grid?.month, selected };

  const loadSerial = useRef(0);
  const load = async (year?: number, month?: number, selectIso?: string) => {
    const serial = ++loadSerial.current;
    setFailedLoad(null);
    const g = await api.calendar(year, month).catch(() => null);
    if (!g) {
      if (serial === loadSerial.current) setFailedLoad({ year, month, selectIso });
      return;
    }
    if (serial !== loadSerial.current) return;
    setGrid(g);
    const todayCell = g.cells.find((c) => c && c.jalali === g.today);
    const next =
      selectIso && g.cells.some((c) => c && c.gregorian === selectIso)
        ? selectIso
        : todayCell?.gregorian ?? g.cells.find((c) => c)?.gregorian ?? null;
    setSelected(next);
    if (next) onSelectDay(next, isoToJalaliPretty(next));
  };

  useEffect(() => {
    const { year, month, selected: day } = current.current;
    void load(year, month, day || undefined);
    return () => { loadSerial.current += 1; };
  }, [reloadKey]);

  const listRef = useRef<HTMLElement>(null);
  const lastTap = useRef<{ day: string; at: number } | null>(null);
  const holdTimer = useRef<number | null>(null);
  const held = useRef(false);

  const pick = (gregorian: string) => {
    setSelected(gregorian);
    onSelectDay(gregorian, isoToJalaliPretty(gregorian));
  };

  const compose = (gregorian: string) => {
    pick(gregorian);
    onComposeDay?.(gregorian, isoToJalaliPretty(gregorian));
  };

  /** One tap: select and scroll to that day's list. Two quick taps: write a task for that day. */
  const tapDay = (gregorian: string) => {
    if (held.current) { held.current = false; return; }
    const now = Date.now();
    if (lastTap.current && lastTap.current.day === gregorian && now - lastTap.current.at < 350) {
      lastTap.current = null;
      compose(gregorian);
      return;
    }
    lastTap.current = { day: gregorian, at: now };
    pick(gregorian);
    window.setTimeout(() => listRef.current?.scrollIntoView?.({ behavior: "smooth", block: "start" }), 50);
  };

  const startHold = (gregorian: string) => {
    held.current = false;
    if (holdTimer.current) window.clearTimeout(holdTimer.current);
    holdTimer.current = window.setTimeout(() => { held.current = true; compose(gregorian); }, 500);
  };
  const endHold = () => { if (holdTimer.current) { window.clearTimeout(holdTimer.current); holdTimer.current = null; } };

  const jumpTo = async (iso: string) => {
    const tup = isoToJalaliTuple(iso);
    if (!tup) return;
    const [y, m] = tup;
    if (!grid || grid.year !== y || grid.month !== m) {
      await load(y, m, iso);
      return;
    }
    pick(iso);
  };

  if (failedLoad) {
    return (
      <div className="flex-1 p-4 text-center">
        <p role="status" className="text-sm text-ink-muted">تقویم باز نشد.</p>
        <button type="button" className="mt-2 min-h-11 rounded-xl bg-accent px-4 text-sm text-accent-ink"
          onClick={() => void load(failedLoad.year, failedLoad.month, failedLoad.selectIso)}>
          تلاش دوباره
        </button>
      </div>
    );
  }
  if (!grid) {
    return (
      <div className="flex-1 overflow-y-auto overflow-x-hidden p-4 pb-28 min-w-0">
        <div className="h-64 animate-pulse rounded-2xl bg-surface-subtle" />
      </div>
    );
  }

  const selectedCell = grid.cells.find((c) => c && c.gregorian === selected) || null;
  const todayIso = grid.cells.find((c) => c && c.jalali === grid.today)?.gregorian ?? fallbackToday ?? null;

  const chips = todayIso
    ? [
        { id: "today", label: "امروز", iso: todayIso },
        { id: "tomorrow", label: "فردا", iso: addDaysIso(todayIso, 1) },
        { id: "week", label: "این هفته", iso: fridayThisWeekIso(todayIso) },
        { id: "next", label: "هفته بعد", iso: addDaysIso(todayIso, 7) },
      ]
    : [];

  return (
    <div className="flex-1 overflow-y-auto overflow-x-hidden p-4 pb-28 min-w-0 bg-canvas">
      {/* Month Header */}
      <div className="flex items-center justify-between mb-4 gap-2">
        <button
          type="button"
          aria-label="قبلی"
          className="min-h-[44px] min-w-[44px] flex items-center justify-center rounded-xl border border-border bg-surface hover:bg-surface-subtle text-ink transition-colors"
          onClick={() => {
            const m = grid.month === 1 ? 12 : grid.month - 1;
            const y = grid.month === 1 ? grid.year - 1 : grid.year;
            load(y, m);
          }}
        >
          <ChevronRight className="w-5 h-5" />
        </button>

        <div className="flex flex-col items-center gap-0.5">
          <h2 className="text-lg font-bold text-ink">
            {MONTHS[grid.month - 1]} {faDigits(String(grid.year))}
          </h2>
          <p className="text-xs text-ink-muted">نمای ماهانه · انتخاب روز برای کار جدید</p>
        </div>

        <button
          type="button"
          aria-label="بعدی"
          className="min-h-[44px] min-w-[44px] flex items-center justify-center rounded-xl border border-border bg-surface hover:bg-surface-subtle text-ink transition-colors"
          onClick={() => {
            const m = grid.month === 12 ? 1 : grid.month + 1;
            const y = grid.month === 12 ? grid.year + 1 : grid.year;
            load(y, m);
          }}
        >
          <ChevronLeft className="w-5 h-5" />
        </button>
      </div>

      {/* Quick date chips */}
      <div className="flex gap-2 overflow-x-auto pb-1 mb-3 no-scrollbar">
        {todayIso && (
          <button
            type="button"
            onClick={() => void jumpTo(todayIso)}
            className="shrink-0 min-h-[36px] px-3 rounded-xl border border-border bg-surface text-xs font-medium text-ink hover:bg-surface-subtle transition-colors"
          >
            امروز
          </button>
        )}
        {chips.slice(1).map((c) => (
          <button
            key={c.id}
            type="button"
            onClick={() => void jumpTo(c.iso)}
            className={cn(
              "shrink-0 min-h-[36px] px-3 rounded-xl text-xs font-medium border transition-colors",
              selected === c.iso
                ? "bg-accent text-accent-ink border-accent"
                : "bg-surface text-ink border-border hover:bg-surface-subtle"
            )}
          >
            {c.label}
          </button>
        ))}
      </div>

      {/* Calendar Grid */}
      <div className="bg-surface rounded-2xl border border-border p-2 min-[360px]:p-3 mb-4">
        <div role="group" aria-label="نمای تقویم" className="mb-3 flex gap-0.5 rounded-[13px] border border-border bg-canvas p-[3px]">
          {([["due", "سررسیدها", CalendarClock], ["done", "انجام‌شده‌ها", CheckCheck]] as const).map(([key, label, Icon]) => (
            <button
              key={key}
              type="button"
              aria-pressed={mode === key}
              onClick={() => setMode(key)}
              className={cn(
                "flex min-h-9 flex-1 items-center justify-center gap-1.5 rounded-[10px] text-xs font-bold transition-colors",
                mode === key ? "bg-accent text-accent-ink" : "text-ink-muted hover:bg-surface-subtle",
              )}
            >
              <Icon className="h-4 w-4" aria-hidden /> {label}
            </button>
          ))}
        </div>

        {/* Weekday headers */}
        <div className="grid grid-cols-7 gap-1 text-center mb-2">
          {WEEK.map((d) => (
            <div key={d} className="text-xs font-semibold text-ink-muted py-1">
              {d}
            </div>
          ))}
        </div>

        {/* Day cells */}
        <div>
          <div className="grid grid-cols-7 gap-0.5 min-[360px]:gap-1">
            {grid.cells.map((cell, idx) => {
              if (!cell) return <div key={`e-${idx}`} />;
              const isToday = cell.gregorian === todayIso;
              const isSel = cell.gregorian === selected;
              const future = Boolean(todayIso && cell.gregorian > todayIso);
              const past = Boolean(todayIso && cell.gregorian < todayIso);
              const d = deadline(cell);
              const doneCount = Number(cell.stats?.done ?? cell.done_count) || 0;
              const kind = d.total === 0 ? "none" : past && d.total > d.onTime ? "missed" : isToday && d.open > 0 ? "pending" : future ? "planned" : "ok";
              const pretty = faDigits(isoToJalaliPretty(cell.gregorian));
              const msg = mode === "done"
                ? (future ? "پیش رو" : `${fa(doneCount)} کار انجام شد`)
                : d.total === 0 ? "بدون سررسید" : `${fa(d.total)} سررسید، ${fa(d.onTime)} به‌موقع${kind === "missed" ? `، ${fa(d.total - d.onTime)} خارج از موعد` : ""}`;
              return (
                <button
                  type="button"
                  key={cell.gregorian}
                  onClick={() => tapDay(cell.gregorian)}
                  onPointerDown={() => startHold(cell.gregorian)}
                  onPointerUp={endHold}
                  onPointerLeave={endHold}
                  onPointerCancel={endHold}
                  onContextMenu={(event) => event.preventDefault()}
                  aria-pressed={isSel}
                  aria-label={`${pretty}، ${msg}`}
                  style={mode === "done" && !future ? ({ "--heat": `${Math.min(4, doneCount) * 18}%` } as CSSProperties) : undefined}
                  className={cn(
                    "min-h-[52px] rounded-xl p-1 flex flex-col items-center justify-center gap-1 transition-colors",
                    mode === "done" && !isSel && !future && "wg-heat",
                    isSel
                      ? "bg-accent text-accent-ink"
                      : isToday
                        ? "ring-[1.5px] ring-inset ring-accent text-accent"
                        : future
                          ? "text-ink-muted hover:bg-surface-subtle"
                          : mode === "due" && kind === "missed"
                            ? "bg-[color-mix(in_srgb,var(--color-late-soft)_63%,transparent)] text-ink"
                            : "hover:bg-surface-subtle text-ink",
                  )}
                >
                  <span className="text-sm tabular-nums font-semibold" aria-hidden>{faDigits(String(cell.day))}</span>
                  {mode === "done" ? (
                    <small className="text-[10px] font-semibold tabular-nums" aria-hidden>{future ? "–" : fa(doneCount)}</small>
                  ) : (
                    <span
                      aria-hidden
                      className={cn(
                        "flex h-1 w-[68%] overflow-hidden rounded-sm",
                        kind === "none" && "invisible",
                        kind === "missed" ? "wg-hatch h-[5px]" : kind === "pending" ? "bg-pending" : kind === "planned" ? "ring-1 ring-inset ring-current opacity-65" : isSel ? "bg-white/30" : "bg-track",
                      )}
                    >
                      <i className={cn("h-full", isSel ? "bg-[#abf4ca]" : "bg-good")} style={{ width: `${d.total ? Math.round((d.onTime / d.total) * 100) : 0}%` }} />
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        </div>

        {/* Legend: shapes, not colour alone */}
        {mode === "due" ? (
          <div className="mt-3 flex flex-wrap justify-center gap-x-4 gap-y-1 text-[11px] text-ink-muted">
            <span className="flex items-center gap-1.5"><span className="inline-block h-1 w-4 rounded-sm bg-good" />به‌موقع</span>
            <span className="flex items-center gap-1.5"><span className="inline-block h-1 w-4 rounded-sm bg-pending" />باز امروز</span>
            <span className="flex items-center gap-1.5"><span className="wg-hatch inline-block h-[5px] w-4 rounded-sm" />خارج از موعد</span>
            <span className="flex items-center gap-1.5"><span className="inline-block h-1 w-4 rounded-sm ring-1 ring-inset ring-current opacity-65" />پیش رو</span>
          </div>
        ) : (
          <div className="mt-3 flex items-center justify-center gap-2 text-[11px] text-ink-muted">
            کمتر
            {[0, 1, 2, 3, 4].map((n) => (
              <span key={n} className="wg-heat inline-block h-3 w-4 rounded border border-border" style={{ "--heat": `${n * 18}%` } as CSSProperties} />
            ))}
            بیشتر
          </div>
        )}
      </div>

      {/* Selected Day Details */}
      {selectedCell && (() => {
        const d = deadline(selectedCell);
        const doneRows = selectedCell.done_items ?? selectedCell.items.filter((it) => it.status === "done");
        const dueRows = [...selectedCell.items].sort((a, b) => Number(a.status === "done") - Number(b.status === "done"));
        const rows = mode === "done" ? doneRows : dueRows;
        const isFuture = Boolean(todayIso && selectedCell.gregorian > todayIso);
        return (
        <div className="mb-6">
          <div className="flex items-baseline justify-between mb-3 gap-2">
            <h3 className="text-base font-bold text-ink">
              {selectedCell.gregorian === todayIso ? "امروز" : faDigits(isoToJalaliPretty(selectedCell.gregorian))}
              {selectedCell.gregorian === todayIso && (
                <span className="text-xs font-medium text-accent mr-2">{faDigits(isoToJalaliPretty(selectedCell.gregorian))}</span>
              )}
            </h3>
            <span className="text-xs text-ink-muted tabular-nums">
              {mode === "done"
                ? (isFuture ? "هنوز نیامده" : `${fa(doneRows.length)} کار انجام شد`)
                : `${fa(d.total)} سررسید، ${fa(d.onTime)} به‌موقع${d.stopped ? `، ${fa(d.stopped)} متوقف` : ""}`}
            </span>
          </div>

          <div className="mb-3 flex flex-wrap gap-2">
            {selectedCell.gregorian === todayIso && onGoToday && (
              <button
                type="button"
                onClick={onGoToday}
                className="min-h-11 px-3 rounded-xl border border-border bg-surface text-xs font-medium text-ink hover:bg-surface-subtle transition-colors"
              >
                ← لیست امروز
              </button>
            )}
            {onSelectTime && (
              <button
                type="button"
                aria-label="ساعت یادآوری کار تازه"
                onClick={() => setShowTime(true)}
                className="flex min-h-11 items-center gap-1.5 rounded-xl px-3 text-xs font-medium text-ink-secondary border border-border bg-surface hover:bg-surface-subtle transition-colors"
              >
                <Clock className="h-3.5 w-3.5" aria-hidden />
                {remindTime ? `یادآوری کار تازه ${faDigits(remindTime)}` : "ساعت یادآوری"}
              </button>
            )}
          </div>
          <TimeSheet
            open={showTime}
            onClose={() => setShowTime(false)}
            title="ساعت یادآوری کار تازه"
            value={remindTime ?? null}
            onChange={(next) => onSelectTime?.(next)}
            relative={selectedCell.gregorian === todayIso}
            clearLabel="بدون یادآوری"
          />

          {/* Task list for the selected day */}
          <section ref={listRef} aria-label={mode === "done" ? "انجام‌شده‌های این روز" : "سررسیدهای این روز"} className="scroll-mt-2">
            {rows.length === 0 ? (
              <div className="rounded-2xl border border-border bg-surface p-5 text-center text-sm text-ink-secondary">
                {mode === "done"
                  ? (isFuture ? "این روز هنوز نیامده است." : "در این روز کاری انجام نشده است.")
                  : "برای این روز کاری ثبت نشده است. از کادر پایین می‌توانید کار جدیدی برای همین روز ثبت کنید."}
              </div>
            ) : (
              <div className="overflow-hidden rounded-2xl border border-border bg-surface divide-y divide-border">
                {rows.map((it) => {
                  const done = it.status === "done";
                  const stopNote = routineNote(it);
                  const stopped = Boolean(stopNote) && !done;
                  const doneDay = it.completed_at ? it.completed_at : null;
                  const late = Boolean(done && doneDay && it.due_on && localIsoDay(doneDay) > it.due_on);
                  const hour = stopped || done ? "" : reminderLabel(reminderDisplay(it));
                  const meta = done
                    ? [late ? "دیرتر از موعد" : "انجام شد", doneDay ? formatInstant(doneDay, { day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" }) : "زمان انجام نامعلوم"]
                    : stopped
                      ? [stopNote]
                      : [it.planned_on === selected ? "روز انجام" : "", it.due_on === selected ? "سررسید" : ""];
                  const canComplete = onComplete && it.okr_level === "task" && !stopped && (it.status === "not_started" || it.status === "in_progress");
                  return (
                    <div key={it.id} className="flex min-h-14 items-center px-1">
                      {canComplete ? (
                        <button type="button" aria-label={`انجام شد: ${it.title}`}
                          disabled={!!completing} aria-busy={completing === it.id}
                          onClick={async () => {
                            if (completing) return;
                            if (it.completion_available_on && todayIso && it.completion_available_on > todayIso) {
                              onOpen(it);
                              return;
                            }
                            setCompleting(it.id);
                            try { await onComplete(it); } finally { setCompleting(null); }
                          }}
                          className="grid h-11 w-11 shrink-0 place-items-center rounded-full text-ink-muted hover:bg-accent-soft hover:text-accent disabled:opacity-50">
                          <Circle size={23} strokeWidth={1.6} aria-hidden />
                        </button>
                      ) : (
                        <span className="grid w-11 shrink-0 place-items-center text-ink-muted" aria-hidden>
                          {done ? <Check className="h-5 w-5 text-good" /> : stopped ? (it.routine_state === "paused" ? <PauseCircle size={20} /> : <BellOff size={18} />) : <CalendarClock size={18} />}
                        </span>
                      )}
                      <button type="button" onClick={() => onOpen(it)}
                        className="flex min-h-14 min-w-0 flex-1 items-center gap-2 rounded-xl py-2.5 pe-2 text-right hover:bg-surface-subtle">
                        <span className="min-w-0 flex-1">
                          <span className={cn("block text-sm font-semibold break-words", done || stopped ? "text-ink-muted" : "text-ink", done && "line-through")}>{it.title}</span>
                          <span className={cn("mt-0.5 flex flex-wrap items-center gap-x-1.5 text-xs", late ? "text-late" : "text-ink-muted")}>
                            {meta.filter(Boolean).join(" · ")}
                            {hour && <span className="font-semibold text-warning">{faDigits(hour)}</span>}
                          </span>
                        </span>
                        <ChevronLeft className="h-4 w-4 shrink-0 text-ink-muted" aria-hidden />
                      </button>
                    </div>
                  );
                })}
              </div>
            )}
          </section>
        </div>
        );
      })()}

      <ReminderAttention
        reminders={reminders}
        visibleIds={(mode === "done" ? selectedCell?.done_items : selectedCell?.items)?.map((item) => item.id) || []}
        items={items}
        onOpen={onOpen}
      />
    </div>
  );
}

