import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { Bell, BellOff, ChevronDown, PauseCircle, Repeat2, Sparkles, Trash2, X } from "lucide-react";
import {
  KR_STATUS_OPTIONS,
  PRIORITY_OPTIONS,
  THEMES,
  allowsOptionalKpi,
  canHaveMetric,
  hasImportanceUrgency,
  hasKpi,
  metricCaption,
} from "../copy";
import { OKR_LABEL, RECURRENCE_LABEL, STATUS_LABEL, type Recurrence, type Status, type WorkItem } from "../types";
import type { CreateCheckInPayload, DeleteMode, ExecutionMutationResponse } from "../api";
import { JalaliDatePicker } from "./JalaliDatePicker";
import { MetricLoud } from "./MetricLoud";
import { TimeSheet } from "./TimePickerSheet";
import { DeleteSheet } from "./DeleteSheet";
import { cn } from "../lib/utils";
import { faDigits, prettyIso } from "../jalali";
import { reminderDisplay, reminderLabel } from "../reminderDisplay";
import { FLAG_LOOK, LookIcon, statusLook, type Look } from "../statusStyle";

interface Props {
  item: WorkItem;
  todayIso: string;
  offline: boolean;
  parentTitle?: string;
  onHierarchy?: () => void;
  onAssistant?: (prompt: string) => void;
  onSelectParent?: () => void;
  attachContext?: string;
  backLabel?: string;
  onClose: () => void;
  onPatch: (id: string, body: Record<string, unknown>) => void | Promise<unknown>;
  onCheckIn: (id: string, body: Omit<CreateCheckInPayload, "idempotency_key">) => Promise<ExecutionMutationResponse | { pending: true }>;
  onMetric: (id: string, n: number) => void;
  onDelete: (id: string, mode: DeleteMode) => Promise<void>;
  /** Active daily/weekly tasks directly under this initiative (completing it ends them). */
  routineChildren?: number;
}

const field = "mt-1 w-full rounded-xl border border-border bg-surface p-3 text-base text-ink focus:outline-none focus:ring-2 focus:ring-accent/40";
const STATUS_ORDER: Status[] = ["not_started", "in_progress", "done", "dropped"];

function Chip({ on, onClick, children, label, look, disabled }: { disabled?: boolean; on: boolean; onClick: () => void; children: ReactNode; label?: string; look?: Look }) {
  return (
    <button type="button" aria-pressed={on} aria-label={label} disabled={disabled} onClick={onClick}
      className={cn("inline-flex min-h-11 items-center justify-center gap-1.5 rounded-xl border px-2 text-sm font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50",
        on ? (look?.on ?? "border-accent bg-accent-soft text-ink") : cn("bg-surface hover:border-accent/50", look?.off ?? "border-border text-ink-secondary"))}>
      {look && <LookIcon look={look} />}
      {children}
    </button>
  );
}

/** Item sheet: the few fields you use every day, the rest folded under «بیشتر». */
export function ItemSheet({
  item,
  todayIso,
  offline,
  parentTitle,
  onHierarchy,
  onAssistant,
  onSelectParent,
  attachContext,
  backLabel = "بستن",
  onClose,
  onPatch,
  onCheckIn,
  onMetric,
  onDelete,
  routineChildren = 0,
}: Props) {
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  const returnFocusRef = useRef<HTMLElement | null>(null);
  const [title, setTitle] = useState(item.title);
  const [body, setBody] = useState(item.body || "");
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState("");
  const [checkingIn, setCheckingIn] = useState(false);
  const [savingRepeat, setSavingRepeat] = useState(false);
  const [choosingDone, setChoosingDone] = useState(false);
  const availableOn = item.completion_available_on;
  const tooEarly = Boolean(todayIso && availableOn && availableOn > todayIso && item.status !== "done");
  const level = item.okr_level;
  const optional = allowsOptionalKpi(level);
  const [kpiOn, setKpiOn] = useState(optional ? hasKpi(item) : canHaveMetric(level));
  const [estimate, setEstimate] = useState(item.estimated_minutes?.toString() || "");
  useEffect(() => { setChoosingDone(false); }, [item.id, item.recurrence, item.status, item.due_on]);
  const [remindOpen, setRemindOpen] = useState(false);
  const remind = reminderDisplay(item);

  useEffect(() => { setTitle(item.title); setBody(item.body || ""); setEstimate(item.estimated_minutes?.toString() || ""); }, [item.id, item.title, item.body, item.estimated_minutes]);

  useEffect(() => {
    returnFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    closeButtonRef.current?.focus();
    return () => { if (returnFocusRef.current?.isConnected) returnFocusRef.current.focus(); };
  }, []);

  const patch = async (body: Record<string, unknown>) => {
    setError("");
    try { await onPatch(item.id, body); } catch (reason) { setError(reason instanceof Error && reason.message ? reason.message : "ذخیره نشد. دوباره امتحان کنید."); }
  };

  const handleDialogKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (deleting || remindOpen) return;
    if (event.key === "Escape") { event.preventDefault(); onClose(); return; }
    if (event.key !== "Tab") return;
    const dialog = dialogRef.current;
    if (!dialog) return;
    const focusable = Array.from(dialog.querySelectorAll<HTMLElement>('a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])'))
      .filter((element) => element.getClientRects().length > 0);
    if (!focusable.length) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
  };

  const saveTitle = () => {
    const clean = title.trim();
    if (!clean) { setTitle(item.title); return; }
    if (clean !== item.title) void patch({ title: clean });
  };

  const setStatus = async (next: Status, choice?: "once" | "finish") => {
    if (checkingIn) return;
    if (next === item.status) { setChoosingDone(false); return; }
    if (next === "done" && repeating && !choice) {
      setChoosingDone(true);
      return;
    }
    setChoosingDone(false);
    if (next === "done" && level === "task") {
      setError("");
      setCheckingIn(true);
      try {
        await onCheckIn(item.id, {
          result: "done", expected_updated_at: item.updated_at, actual_minutes: null, duration_source: null,
          friction: "", focus_block_id: null, corrects_id: null,
          ...(choice === "finish" ? { routine_action: "finish" } : choice && tooEarly ? { routine_action: "early" } : {}),
        });
      } catch (reason) {
        setError(reason instanceof Error && reason.message && !(reason instanceof TypeError)
          ? reason.message : "انجام کار ثبت نشد. اتصال را بررسی کنید و دوباره امتحان کنید.");
      } finally {
        setCheckingIn(false);
      }
      return;
    }
    if (choice === "finish") await patch({ status: next, recurrence: "none", remind_time: null });
    else if (choice && tooEarly) await patch({ status: next, routine_action: "early" });
    else await patch({ status: next });
  };

  const saveEstimate = () => {
    const parsed = estimate ? Number(estimate) : null;
    if (parsed != null && (!Number.isInteger(parsed) || parsed < 1 || parsed > 1440)) { setError("زمان تقریبی باید بین ۱ تا ۱۴۴۰ دقیقه باشد."); return; }
    if (parsed !== (item.estimated_minutes ?? null)) void patch({ estimated_minutes: parsed });
  };

  const showStatus = level === "task" || level === "initiative";
  const showDue = level === "task" || level === "initiative";
  const showImpUrg = hasImportanceUrgency(level);
  const showMetric = canHaveMetric(level) || (optional && kpiOn);
  const decomposed = item.status === "decomposed";
  const important = (item.importance ?? 1) >= 3;
  const urgent = (item.urgency ?? 1) >= 3;
  const routineEnded = item.routine_state === "ended" || Boolean(item.recurrence_stop_reason);
  const routinePaused = !routineEnded && item.routine_state === "paused";
  const repeating = (item.recurrence === "daily" || item.recurrence === "weekly") && item.status !== "dropped";
  const cadence = item.recurrence !== "none" ? item.recurrence : (item.recurrence_stopped_from as Recurrence | undefined);

  return (
    <div ref={dialogRef} role="dialog" aria-modal="true" aria-label={item.title} tabIndex={-1}
      className="fixed inset-0 z-50 flex items-end justify-center bg-black/40 pt-[env(safe-area-inset-top)] sm:items-center"
      onClick={onClose} onKeyDown={handleDialogKeyDown}>
      <div dir="rtl" className="safe-pb max-h-[90vh] w-full space-y-4 overflow-y-auto overflow-x-hidden rounded-t-3xl border border-border bg-surface p-5 text-ink shadow-xl sm:max-w-lg sm:rounded-2xl" onClick={(event) => event.stopPropagation()}>
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0 flex-1">
            <p className="flex flex-wrap items-center gap-1.5 text-xs text-ink-muted">
              {level && <span className="rounded-md bg-accent-soft px-2 py-0.5 font-semibold text-accent">{item.is_project && level === "initiative" ? "پروژه" : OKR_LABEL[level]}</span>}
              {parentTitle ? (
                <button type="button" onClick={onHierarchy} disabled={!onHierarchy} className="truncate hover:text-ink disabled:cursor-default">زیرمجموعهٔ «{parentTitle}»</button>
              ) : level !== "objective" ? (
                onHierarchy ? <button type="button" onClick={onHierarchy} className="font-medium text-accent hover:underline">مستقل · اتصال به درخت</button> : <span>مستقل</span>
              ) : null}
            </p>
            <label htmlFor={`item-sheet-title-${item.id}`} className="sr-only">عنوان</label>
            <input id={`item-sheet-title-${item.id}`} value={title} maxLength={300} onChange={(event) => setTitle(event.target.value)} onBlur={saveTitle}
              onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); (event.target as HTMLInputElement).blur(); } }}
              className="mt-1.5 w-full rounded-lg border border-transparent bg-transparent px-1 py-1 text-lg font-bold leading-snug text-ink hover:border-border focus:border-accent focus:outline-none" />
          </div>
          <button ref={closeButtonRef} type="button" onClick={onClose} aria-label={backLabel}
            className="-ml-2 -mt-1 flex h-11 w-11 shrink-0 items-center justify-center rounded-xl text-ink-secondary hover:bg-surface-subtle"><X className="h-5 w-5" /></button>
        </div>

        {attachContext && <p className="rounded-xl border border-warning/40 bg-warning-soft/50 p-3 text-xs text-ink">{attachContext}</p>}
        {onSelectParent && (
          <button type="button" onClick={onSelectParent} className="min-h-11 w-full rounded-xl bg-accent px-4 text-sm font-semibold text-accent-ink">انتخاب به‌عنوان والد</button>
        )}
        {decomposed && <p className="rounded-xl bg-surface-subtle p-3 text-xs leading-6 text-ink-secondary" role="status">این کار به کارهای کوچک‌تر شکسته شده است.</p>}

        {(routineEnded || routinePaused) && (
          <div role="status" className="rounded-xl border border-border bg-surface-subtle p-3 text-xs leading-6 text-ink-secondary">
            <p className="flex items-center gap-1.5 text-sm font-bold text-ink">
              {routineEnded ? <BellOff className="h-4 w-4" aria-hidden /> : <PauseCircle className="h-4 w-4" aria-hidden />}
              {routineEnded ? "تکرار پایان یافت" : "تکرار موقتاً متوقف است"}
            </p>
            <p className="mt-1">
              {routineEnded
                ? `این کار${cadence && cadence !== "none" ? ` (${RECURRENCE_LABEL[cadence]})` : ""} با انجام ابتکار عملش متوقف شد. یادآوری و نوبت تازه ندارد و سابقه‌اش حفظ شده است.`
                : `${cadence && cadence !== "none" ? `${RECURRENCE_LABEL[cadence]} · ` : ""}بالادستیِ این کار بسته است. با باز شدن دوباره، از نوبت بعدی ادامه می‌دهد و روزهای توقف از دست‌رفته حساب نمی‌شوند.`}
            </p>
            {routineEnded && !offline && (
              <button type="button" onClick={() => void patch({ restart_routine: true })}
                className="mt-2 inline-flex min-h-11 items-center gap-1.5 rounded-xl border border-accent px-3 text-sm font-semibold text-accent hover:bg-accent-soft">
                <Repeat2 className="h-4 w-4" aria-hidden />
                شروع دوبارهٔ تکرار
              </button>
            )}
          </div>
        )}

        {showStatus && !decomposed && !routineEnded && !routinePaused && (
          <div role="group" aria-label="وضعیت" className="grid grid-cols-2 gap-1.5">
            {STATUS_ORDER.map((key) => (
              <Chip key={key} look={statusLook(key)} on={item.status === key}
                disabled={checkingIn || savingRepeat} onClick={() => void setStatus(key)}>
                {STATUS_LABEL[key]}
              </Chip>
            ))}
            {choosingDone && repeating && (
              <div role="group" aria-label="انجام کار تکراری" className="col-span-2 mt-1 rounded-2xl bg-accent-soft p-3">
                <p className="mb-2 text-sm font-bold text-ink">
                  {tooEarly ? `نوبت ${faDigits(prettyIso(item.due_on || item.planned_on))} را زودتر انجام دادید؟` : "تکرار این کار ادامه پیدا کند؟"}
                </p>
                <button type="button" disabled={checkingIn} onClick={() => void setStatus("done", "once")}
                  className="flex min-h-12 w-full items-center justify-between gap-2 rounded-xl bg-accent px-3 text-sm font-bold text-accent-ink">
                  فقط این نوبت <span className="text-xs font-medium">ادامهٔ تکرار</span>
                </button>
                <button type="button" disabled={checkingIn} onClick={() => void setStatus("done", "finish")}
                  className="mt-2 min-h-12 w-full rounded-xl border border-accent/25 bg-surface px-2 text-sm font-bold text-accent">
                  انجام شد و پایان تکرار
                </button>
                <div className="flex items-center justify-between gap-2">
                  <small className="text-xs text-ink-secondary">با پایان تکرار، یادآوری هم قطع می‌شود.</small>
                  <button type="button" onClick={() => setChoosingDone(false)} className="min-h-11 shrink-0 px-1 text-xs font-medium">انصراف</button>
                </div>
              </div>
            )}
          </div>
        )}
        {error && <p className="text-sm text-danger" role="alert">{error}</p>}
        {level === "initiative" && item.status !== "done" && routineChildren > 0 && (
          <p className="text-xs leading-6 text-ink-muted">
            با انجام این ابتکار، تکرار {new Intl.NumberFormat("fa-IR").format(routineChildren)} کار تکراری زیرش پایان می‌یابد. تا چند لحظه بعد می‌توانید آن را لغو کنید.
          </p>
        )}

        {showDue && (
          <div className="space-y-1.5">
            <div className="rounded-2xl border border-border bg-surface-subtle p-2">
              <div className="flex items-center gap-3">
                <span className="w-[4.5rem] shrink-0 ps-1 text-xs font-medium text-ink-secondary">سررسید</span>
                <div className="min-w-0 flex-1">
                  <JalaliDatePicker title="سررسید" value={item.due_on} pretty={item.jalali_due?.pretty} todayIso={todayIso} onChange={(iso) => void patch({ due_on: iso })} />
                </div>
              </div>
              {!routineEnded && !routinePaused && item.status !== "done" && (
                <>
                  <div className="mt-2 flex items-center gap-2" role="group" aria-label="تکرار">
                    <span className="flex w-[4.5rem] shrink-0 items-center gap-1 ps-1 text-xs font-medium text-ink-secondary"><Repeat2 size={15} />تکرار</span>
                    <div className="grid flex-1 grid-cols-3 gap-1 rounded-xl bg-surface p-1">
                      {(["none", "daily", "weekly"] as const).map((option) => (
                        <button key={option} type="button" aria-pressed={(item.recurrence || "none") === option}
                          disabled={checkingIn || savingRepeat || offline} onClick={() => {
                            if (option === item.recurrence) return;
                            setChoosingDone(false);
                            setSavingRepeat(true);
                            void patch({ recurrence: option }).finally(() => setSavingRepeat(false));
                          }}
                          className="min-h-11 rounded-lg text-xs font-medium text-ink-secondary hover:bg-accent-soft aria-pressed:bg-accent aria-pressed:text-accent-ink disabled:opacity-50">
                          {option === "none" ? "یک‌بار" : RECURRENCE_LABEL[option]}
                        </button>
                      ))}
                    </div>
                  </div>
                  <button type="button" onClick={() => setRemindOpen(true)} aria-haspopup="dialog"
                    aria-label={remind ? `یادآوری ساعت ${faDigits(remind.time)}${remind.snoozed ? " (تعویق)" : ""}` : "افزودن یادآوری"}
                    className="mt-2 flex min-h-12 w-full items-center gap-2 rounded-xl px-2 text-sm text-ink hover:bg-surface">
                    <Bell size={17} className="text-accent" aria-hidden />
                    <span className="font-medium">یادآوری</span>
                    <span className="ms-auto text-sm font-semibold tabular-nums text-accent">
                      {remind ? faDigits(reminderLabel(remind)) : "افزودن ساعت"}
                    </span>
                    <ChevronDown size={16} className="text-ink-muted" aria-hidden />
                  </button>
                </>
              )}
            </div>
            <TimeSheet
              open={remindOpen}
              onClose={() => setRemindOpen(false)}
              title="ساعت یادآوری"
              context={item.title}
              value={item.remind_time ? item.remind_time.slice(0, 5) : null}
              relative={(item.due_on || item.planned_on || todayIso) === todayIso}
              clearLabel="حذف یادآوری"
              testId={`time-sheet-item-${item.id}`}
              note={remind?.snoozed ? (
                <p className="rounded-xl bg-accent-soft px-3 py-2 text-xs text-ink" role="status">
                  به تعویق افتاده؛ ساعت {faDigits(remind.time)} دوباره یادآوری می‌شود.
                  {item.remind_time ? ` ساعت اصلی: ${faDigits(item.remind_time.slice(0, 5))}` : ""}
                </p>
              ) : undefined}
              onChange={(value) => { void patch({ remind_time: value, ...(value && !item.due_on && !item.planned_on ? { due_on: todayIso } : {}) }); }}
            />
          </div>
        )}

        {showDue && (level === "initiative" || showImpUrg) && (
          <div className="space-y-1.5">
            <p className="text-xs font-medium text-ink-muted">اولویت</p>
            {level === "initiative" ? (
              <div role="group" aria-label="اولویت" className="flex flex-wrap gap-2">
                {PRIORITY_OPTIONS.map((option) => (
                  <Chip key={option.value} on={(item.priority || "medium") === option.value} onClick={() => void patch({ priority: option.value })}>{option.label}</Chip>
                ))}
              </div>
            ) : (
              <div role="group" aria-label="اولویت" className="flex gap-2">
                <Chip look={FLAG_LOOK.important} on={important} onClick={() => void patch({ importance: important ? 1 : 3 })}>مهم</Chip>
                <Chip look={FLAG_LOOK.urgent} on={urgent} onClick={() => void patch({ urgency: urgent ? 1 : 3 })}>فوری</Chip>
              </div>
            )}
          </div>
        )}

        {level === "objective" && (
          <div className="grid grid-cols-2 gap-2 text-xs text-ink-muted">
            <label>شروع<JalaliDatePicker title="شروع" value={item.start_on} pretty={item.jalali_start?.pretty} todayIso={todayIso} onChange={(iso) => void patch({ start_on: iso })} /></label>
            <label>پایان<JalaliDatePicker title="پایان" value={item.end_on} pretty={item.jalali_end?.pretty} todayIso={todayIso} onChange={(iso) => void patch({ end_on: iso })} /></label>
          </div>
        )}

        {showMetric && (
          <div className="space-y-2 rounded-2xl border border-border bg-surface-subtle/40 p-3.5">
            <p className="text-xs font-bold text-ink">{metricCaption(level)}</p>
            <MetricLoud item={item} onMetric={onMetric} caption={metricCaption(level)} />
            <div className="grid grid-cols-2 gap-2 text-xs text-ink-muted">
              <label>هدف عددی
                <input type="number" inputMode="decimal" className={field} defaultValue={item.metric_target ?? ""} onBlur={(event) => void patch({ metric_target: event.target.value ? Number(event.target.value) : null })} />
              </label>
              <label>واحد
                <input className={field} defaultValue={item.metric_unit} placeholder="کیلو، فصل" onBlur={(event) => void patch({ metric_unit: event.target.value })} />
              </label>
            </div>
          </div>
        )}

        {item.children_count > 0 && (
          <button type="button" onClick={onHierarchy} disabled={!onHierarchy} className="w-full rounded-xl bg-surface-subtle px-3 py-2.5 text-start text-sm text-ink-secondary disabled:cursor-default">
            {new Intl.NumberFormat("fa-IR").format(item.children_count)} زیرمجموعه{onHierarchy ? " · دیدن در سلسله مراتب" : ""}
          </button>
        )}

        <label className="block text-xs font-medium text-ink">یادداشت
          <textarea value={body} onChange={(event) => setBody(event.target.value)} onBlur={() => { if (body !== (item.body || "")) void patch({ body }); }}
            placeholder="چیزی که می‌خواهید یادتان بماند" className={`${field} min-h-20`} />
        </label>

        <details className="group rounded-xl border border-border">
          <summary className="flex min-h-11 cursor-pointer list-none items-center justify-between px-3.5 text-sm font-medium text-ink">
            بیشتر
            <ChevronDown className="h-4 w-4 text-ink-muted transition-transform group-open:rotate-180" aria-hidden />
          </summary>
          <div className="space-y-3 border-t border-border p-3.5 text-xs text-ink-muted">
            {showDue && (
              <>
                {item.capacity_warning && <p className="text-warning" role="status">{item.capacity_warning}</p>}
                <label className="block">روز انجام
                  <JalaliDatePicker title="روز انجام" value={item.planned_on ?? null} todayIso={todayIso} optional onChange={(iso) => void patch({ planned_on: iso })} />
                </label>
                <label className="block">برای بعد (تا این روز پنهان بماند)
                  <JalaliDatePicker title="پنهان تا این روز" value={item.defer_on} pretty={item.jalali_defer?.pretty} todayIso={todayIso} optional onChange={(iso) => void patch({ defer_on: iso })} />
                </label>
              </>
            )}
            {level === "task" && (
              <label className="block">زمان تقریبی (دقیقه)
                <input type="number" inputMode="numeric" min={1} max={1440} value={estimate} onChange={(event) => setEstimate(event.target.value)} onBlur={saveEstimate} className={field} />
              </label>
            )}
            {optional && (
              <div className="flex items-center justify-between gap-3">
                <span className="text-sm text-ink">معیار عددی</span>
                <Chip on={kpiOn} onClick={() => { const next = !kpiOn; setKpiOn(next); if (!next) void patch({ metric_target: null, metric_current: null, metric_unit: "" }); }}>{kpiOn ? "روشن" : "خاموش"}</Chip>
              </div>
            )}
            {level === "key_result" && (
              <div className="grid grid-cols-2 gap-2">
                <label>تم
                  <select value={item.theme || ""} onChange={(event) => void patch({ theme: event.target.value })} className={field}>
                    <option value="">—</option>
                    {THEMES.map((theme) => <option key={theme} value={theme}>{theme}</option>)}
                  </select>
                </label>
                <label>وضعیت نتیجه
                  <select value={item.okr_status || "active"} onChange={(event) => void patch({ okr_status: event.target.value })} className={field}>
                    {KR_STATUS_OPTIONS.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
                  </select>
                </label>
              </div>
            )}
            {onAssistant && level !== "task" && (
              <button type="button" onClick={() => onAssistant(`«${item.title}» را به ${level === "objective" ? "نتیجه‌های کلیدی" : level === "key_result" ? "ابتکارها" : "وظیفه‌ها"} بشکن.`)}
                className="flex min-h-11 w-full items-center justify-center gap-2 rounded-xl border border-border text-sm font-medium text-ink hover:bg-surface-subtle">
                <Sparkles className="h-4 w-4" aria-hidden />با دستیار بشکن
              </button>
            )}
            {onAssistant && level === "task" && (
              <button type="button" onClick={() => onAssistant(`کار «${item.title}» را به چند قدم کوچک بشکن.`)}
                className="flex min-h-11 w-full items-center justify-center gap-2 rounded-xl border border-border text-sm font-medium text-ink hover:bg-surface-subtle">
                <Sparkles className="h-4 w-4" aria-hidden />با دستیار به قدم‌های کوچک بشکن
              </button>
            )}
          </div>
        </details>

        <button type="button" onClick={() => setDeleting(true)} className="flex min-h-11 w-full items-center justify-center gap-1.5 rounded-xl text-sm font-medium text-danger hover:bg-danger-soft/40">
          <Trash2 className="h-4 w-4" aria-hidden />حذف
        </button>
      </div>

      {deleting && (
        <div onClick={(event) => event.stopPropagation()}>
          <DeleteSheet itemId={item.id} title={item.title} offline={offline} onCancel={() => setDeleting(false)}
            onConfirm={async (mode) => { await onDelete(item.id, mode); setDeleting(false); }} />
        </div>
      )}
    </div>
  );
}
