import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, LoaderCircle, X } from "lucide-react";
import { api, type DraftReceipt, type WeeklyReflectionAnswer, type WeeklyReviewStatus } from "../api";
import { DecisionEvidence, requiresDecisionReview } from "./DecisionEvidence";
import { faDigits, isoToJalaliPretty, prettyIso } from "../jalali";
import type { WeekStats, WorkItem } from "../types";
import { cn } from "../lib/utils";

const REFLECTIONS: Array<{ value: WeeklyReflectionAnswer; label: string }> = [
  { value: "outcome_more_time", label: "نتیجه به زمان بیشتری نیاز دارد" },
  { value: "actions_not_effective", label: "این اقدام‌ها مؤثر نبودند" },
  { value: "external_blocker", label: "مانع بیرونی وجود داشت" },
  { value: "metric_mismatch", label: "این سنجه پیشرفت را نشان نمی‌دهد" },
  { value: "not_sure", label: "هنوز مطمئن نیستم" },
  { value: "skip", label: "فعلاً نمی‌خواهم پاسخ بدهم" },
];

const WEEKDAYS = ["شنبه", "یکشنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه"];

function number(value: number) {
  return new Intl.NumberFormat("fa-IR").format(value);
}

function dayName(iso: string) {
  const sundayFirst = new Date(`${iso}T00:00:00Z`).getUTCDay();
  return WEEKDAYS[(sundayFirst + 1) % 7];
}

function confirmedTime(minutes: number) {
  if (!minutes) return "زمانی ثبت نشده";
  const hours = Math.floor(minutes / 60);
  const remainder = minutes % 60;
  if (!hours) return `${number(remainder)} دقیقه`;
  return remainder ? `${number(hours)} ساعت و ${number(remainder)} دقیقه` : `${number(hours)} ساعت`;
}

function requestKey() {
  return globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random()}`;
}

export function WeeklyReviewSheet({ open, offline, onClose, onSaved, week = null, weekFailed = false, items = [], onOpenItem }: {
  open: boolean;
  offline: boolean;
  onClose: () => void;
  onSaved: () => void;
  /** This week's server counts (/api/stats/): the same numbers as Calendar and Today. */
  week?: WeekStats | null;
  weekFailed?: boolean;
  items?: WorkItem[];
  onOpenItem?: (item: WorkItem) => void;
}) {
  const qc = useQueryClient();
  const layerRef = useRef<HTMLDivElement>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const [reflection, setReflection] = useState<WeeklyReflectionAnswer | "">("");
  const [selectedTasks, setSelectedTasks] = useState<Record<string, string>>({});
  const [message, setMessage] = useState("");
  const [adjustmentMessage, setAdjustmentMessage] = useState("");
  const [instructions, setInstructions] = useState("");
  const [adjustmentDraft, setAdjustmentDraft] = useState<DraftReceipt | null>(null);
  const [acknowledged, setAcknowledged] = useState(false);
  const [acceptedAdjustments, setAcceptedAdjustments] = useState<Array<{ date: string; task_id: string | null; expected_commitment_id: string | null }>>([]);
  const query = useQuery({
    queryKey: ["weekly-review"],
    queryFn: () => api.weeklyReview(),
    enabled: open,
    staleTime: 30_000,
    retry: false,
  });
  const snapshot = query.data;

  useEffect(() => {
    if (!open) return;
    previousFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const focusable = layerRef.current?.querySelector<HTMLElement>("button, select, input, [tabindex]:not([tabindex='-1'])");
    focusable?.focus();
    return () => {
      document.body.style.overflow = previousOverflow;
      previousFocusRef.current?.focus();
    };
  }, [open]);

  useEffect(() => {
    if (!snapshot) return;
    setReflection((snapshot.reflection.answer as WeeklyReflectionAnswer | "") || "");
    setSelectedTasks(Object.fromEntries(snapshot.next_week.days.map((day) => [day.date, day.commitment?.task.id ?? ""])));
    setMessage("");
    setAdjustmentMessage("");
    setAdjustmentDraft(null);
    setAcceptedAdjustments([]);
  }, [snapshot?.next_week.start]);

  const mutation = useMutation({
    mutationFn: (status: WeeklyReviewStatus) => {
      if (!snapshot) throw new Error("مرور هنوز بارگذاری نشده است.");
      return api.submitWeeklyReview({
        week_start: snapshot.week_start,
        status,
        reflection_answer: reflection,
        expected_updated_at: snapshot.review.updated_at,
        idempotency_key: requestKey(),
      });
    },
    onSuccess: (data) => {
      qc.setQueryData(["weekly-review"], data);
      setMessage(data.review.status === "skipped" ? "مرور این هفته رد شد؛ انتخاب‌های برنامه جداگانه باقی می‌مانند." : "مرور این هفته ذخیره شد؛ تغییرهای برنامه جداگانه تأیید می‌شوند.");
      onSaved();
    },
    onError: (error) => setMessage(error instanceof Error ? error.message : "ذخیره نشد. تازه‌سازی کنید و دوباره تلاش کنید."),
  });

  const adjustmentMutation = useMutation({
    mutationFn: () => {
      if (!snapshot) throw new Error("مرور هنوز بارگذاری نشده است.");
      const adjustments = snapshot.next_week.days.flatMap((day) => {
        if (!day.editable) return [];
        const selected = selectedTasks[day.date] || null;
        const current = day.commitment;
        if (selected === (current?.task.id ?? null)) return [];
        if (selected === null && current === null) return [];
        return [{ date: day.date, task_id: selected, expected_commitment_id: current?.id ?? null }];
      });
      return api.createWeeklyAdjustmentDraft({
        week_start: snapshot.week_start,
        adjustments,
        idempotency_key: requestKey(),
      });
    },
    onSuccess: (data) => {
      const adjustments = (data.proposal.adjustments ?? []) as Array<{ date: string; task_id: string | null; expected_commitment_id: string | null }>;
      setAdjustmentDraft(data);
      setAcknowledged(false);
      setAcceptedAdjustments(adjustments);
      setAdjustmentMessage("پیش‌نویس آمادهٔ بازبینی است؛ هنوز تعهدی تغییر نکرده.");
    },
    onError: (error) => setAdjustmentMessage(error instanceof Error ? error.message : "پیش‌نویس تغییرها ساخته نشد."),
  });

  const aiMutation = useMutation({
    mutationFn: () => {
      if (!snapshot) throw new Error("مرور هنوز بارگذاری نشده است.");
      return api.proposeWeeklyAdjustment({ week_start: snapshot.week_start, instructions, idempotency_key: requestKey() });
    },
    onSuccess: (data) => {
      setAdjustmentDraft(data);
      setAcknowledged(false);
      setAcceptedAdjustments((data.proposal.adjustments ?? []) as Array<{ date: string; task_id: string | null; expected_commitment_id: string | null }>);
      setAdjustmentMessage("پیش‌نویس آمادهٔ بازبینی است؛ هنوز تعهدی تغییر نکرده.");
    },
    onError: (error) => setAdjustmentMessage(error instanceof Error ? error.message : "پیشنهاد آماده نشد."),
  });

  const rejectAdjustmentMutation = useMutation({
    mutationFn: () => {
      if (!adjustmentDraft) throw new Error("پیش‌نویس پیدا نشد.");
      return api.rejectDraft(adjustmentDraft.draft_id);
    },
    onSuccess: () => {
      setAdjustmentDraft(null);
      setAcceptedAdjustments([]);
      setAdjustmentMessage("پیش‌نویس رد شد؛ هیچ تغییری اعمال نشد.");
    },
    onError: (error) => setAdjustmentMessage(error instanceof Error ? error.message : "رد پیش‌نویس ثبت نشد."),
  });

  const applyAdjustmentMutation = useMutation({
    mutationFn: () => {
      if (!adjustmentDraft) throw new Error("پیش‌نویس تغییرهای هفته پیدا نشد.");
      return api.applyDraft(adjustmentDraft.draft_id, {
        action: "apply_weekly_adjustments",
        adjustments: acceptedAdjustments,
      }, requestKey(), ...(requiresDecisionReview(adjustmentDraft.decision) && acknowledged ? [true] as const : []));
    },
    onSuccess: async () => {
      await Promise.all([
        qc.invalidateQueries({ queryKey: ["weekly-review"] }),
        qc.invalidateQueries({ queryKey: ["planning-today"] }),
        qc.invalidateQueries({ queryKey: ["planning-commitments"] }),
      ]);
      setAdjustmentDraft(null);
      setAcceptedAdjustments([]);
      setAdjustmentMessage("تغییرهای تأییدشده برای هفتهٔ بعد ذخیره شد.");
      onSaved();
    },
    onError: (error) => setAdjustmentMessage(error instanceof Error ? error.message : "تغییرها ذخیره نشدند؛ پیش‌نویس تازه بسازید."),
  });

  const momentumCopy = useMemo(() => {
    if (!snapshot) return "";
    const { completed, planned, percent } = snapshot.momentum;
    if (percent === null) return "این هفته تعهد راهبردی‌ای برنامه‌ریزی نشده بود.";
    return `${number(completed)} از ${number(planned)} تعهد راهبردی انجام شد · ${number(percent)}٪`;
  }, [snapshot]);

  if (!open) return null;
  return (
    <div
      ref={layerRef}
      className="fixed inset-0 z-[65] flex items-end justify-center bg-black/70 p-3 pt-[max(0.75rem,env(safe-area-inset-top))] sm:items-center sm:p-4"
      onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}
      onKeyDown={(event) => {
        if (event.key === "Escape") onClose();
        if (event.key === "Tab" && layerRef.current) {
          const controls = Array.from(layerRef.current.querySelectorAll<HTMLElement>("button:not(:disabled), select:not(:disabled), input:not(:disabled), [tabindex]:not([tabindex='-1'])"));
          if (!controls.length) return;
          const first = controls[0];
          const last = controls[controls.length - 1];
          if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
          else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
        }
      }}
    >
      <section role="dialog" aria-modal="true" aria-labelledby="weekly-review-title" dir="rtl" className="overscroll-contain flex max-h-[min(92dvh,780px)] w-full max-w-[480px] flex-col overflow-hidden rounded-2xl border border-border-strong bg-surface shadow-2xl">
        <header className="flex shrink-0 items-center justify-between gap-3 border-b border-border px-4 py-3">
          <div>
            <p className="text-xs font-bold text-accent">{snapshot ? faDigits(`${prettyIso(snapshot.week_start)} تا ${prettyIso(snapshot.week_end)}`) : ""}</p>
            <h2 id="weekly-review-title" className="mt-0.5 text-lg font-bold text-ink">مرور هفته</h2>
          </div>
          <button type="button" onClick={onClose} aria-label="بستن مرور هفته" className="grid h-11 w-11 shrink-0 place-items-center rounded-xl text-ink-secondary hover:bg-surface-hover focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus">
            <X aria-hidden="true" className="h-5 w-5" />
          </button>
        </header>

        <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4">
          <WeekEvidence week={week} failed={weekFailed} items={items} onOpenItem={onOpenItem} />
          {query.isPending && <div role="status" className="flex items-center justify-center gap-2 py-12 text-sm text-ink-secondary"><LoaderCircle aria-hidden="true" className="h-5 w-5 animate-spin" />در حال آماده‌کردن گزارش…</div>}
          {query.isError && (
            <div className="rounded-xl border border-danger/60 bg-danger-soft p-4 text-sm text-danger">
              <p>{query.error instanceof Error ? query.error.message : "گزارش بارگذاری نشد."}</p>
              <button type="button" onClick={() => void query.refetch()} className="mt-3 min-h-11 rounded-lg border border-danger px-3 font-bold">تلاش دوباره</button>
            </div>
          )}
          {snapshot && (
            <>
              <section aria-labelledby="weekly-momentum-title" className="rounded-2xl border border-accent bg-accent-soft p-4">
                <h3 id="weekly-momentum-title" className="text-xs font-bold text-accent">حرکت راهبردی</h3>
                <p className="mt-1 text-base font-bold text-ink">{momentumCopy}</p>
                <p className="mt-2 text-xs text-ink-muted">روزهای بدون تعهد در محاسبه نیستند. لغوها و جابه‌جایی‌ها دوباره شمرده نمی‌شوند.</p>
              </section>

              <section aria-labelledby="weekly-summary-title" className="rounded-xl border border-border bg-surface p-4">
                <h3 id="weekly-summary-title" className="text-sm font-bold text-ink">خلاصهٔ هفته بر پایهٔ سابقه</h3>
                <p className="mt-2 text-sm leading-6 text-ink-secondary">{snapshot.summary.text}</p>
              </section>

              <section aria-labelledby="weekly-facts-title" className="rounded-2xl border border-border bg-surface p-4">
                <h3 id="weekly-facts-title" className="mb-3 text-sm font-bold text-ink">آنچه در سابقه ثبت شده</h3>
                <dl className="grid grid-cols-2 gap-2">
                  <Fact label="انجام شد" value={snapshot.execution.done} />
                  <Fact label="بخشی انجام شد" value={snapshot.execution.partly} />
                  <Fact label="شروع نشد" value={snapshot.execution.did_not_start} />
                  <Fact label="نتیجه‌های کلیدی به‌روز" value={snapshot.key_results_updated} />
                </dl>
                <p className="mt-3 border-t border-border pt-3 text-sm text-ink-secondary">زمان تأییدشده: <strong className="text-ink">{confirmedTime(snapshot.execution.confirmed_minutes)}</strong></p>
                <p className="mt-2 text-[11px] leading-5 text-ink-muted">انجام کار و تغییر نتیجهٔ کلیدی جدا گزارش می‌شوند. فقط زمانی جمع شده که خودتان ثبت کرده باشید.</p>
              </section>

              {snapshot.pattern && <p className="rounded-xl border border-border px-4 py-3 text-sm leading-6 text-ink-secondary">{snapshot.pattern.text}</p>}

              {snapshot.execution_outcome_mismatch.detected && (
                <section aria-labelledby="execution-outcome-mismatch-title" className="rounded-xl border border-accent bg-accent-soft p-4">
                  <h3 id="execution-outcome-mismatch-title" className="text-sm font-bold text-ink">اجرای کار و نتیجهٔ کلیدی</h3>
                  <p className="mt-2 text-sm leading-6 text-ink-secondary">{snapshot.execution_outcome_mismatch.statement}</p>
                  <p className="mt-2 text-xs leading-5 text-ink-muted">ممکن است نتیجه به زمان بیشتری نیاز داشته باشد، اقدام مناسب نبوده باشد، مانعی بیرونی وجود داشته باشد یا سنجه نیاز به بازبینی داشته باشد. شما می‌توانید یک مورد را انتخاب کنید یا از پاسخ بگذرید.</p>
                </section>
              )}

              <p className="text-xs leading-5 text-ink-muted">در {number(snapshot.continuity.weeks)} هفتهٔ اخیر، {number(snapshot.continuity.active_weeks)} هفته دست‌کم یک تعهد راهبردی انجام شد.</p>

              {(snapshot.reflection.useful || snapshot.reflection.answer) && (
                <fieldset className="rounded-2xl border border-border p-4">
                  <legend className="px-1 text-sm font-bold text-ink">یک مکث کوتاه، فقط اگر به کارتان می‌آید</legend>
                  <p className="mb-3 text-sm leading-6 text-ink-secondary">{snapshot.reflection.prompt || "اگر خواستید، پاسخ قبلی را تغییر دهید؛ پاسخ دادن اجباری نیست."}</p>
                  <div className="space-y-2">
                    {REFLECTIONS.map((option) => (
                      <button key={option.value} type="button" aria-pressed={reflection === option.value} onClick={() => setReflection(option.value)} className={`min-h-11 w-full rounded-xl border px-3 py-2 text-right text-sm focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus ${reflection === option.value ? "border-accent bg-accent-soft text-ink" : "border-border text-ink-secondary hover:bg-surface-hover"}`}>
                        {option.label}
                      </button>
                    ))}
                  </div>
                </fieldset>
              )}

              <section aria-labelledby="next-week-title" className="space-y-2">
                <div>
                  <h3 id="next-week-title" className="text-sm font-bold text-ink">تعهدهای هفتهٔ بعد</h3>
                  <p className="mt-1 text-xs leading-5 text-ink-muted">پیشنهادها را بررسی کنید؛ فقط پس از تأیید پیش‌نویس به برنامه تبدیل می‌شوند. روز خالی یعنی تعهدی ثبت نشود.</p>
                </div>
                {!adjustmentDraft && <div className="space-y-2">
                  <label htmlFor="weekly-ai-instructions" className="block text-xs text-ink-secondary">راهنمای پیشنهاد (اختیاری)</label>
                  <input id="weekly-ai-instructions" value={instructions} onChange={(event) => setInstructions(event.target.value)} maxLength={1000} disabled={offline || aiMutation.isPending} className="min-h-11 w-full rounded-lg border border-border-strong bg-canvas px-3 text-sm text-ink" />
                  <button type="button" onClick={() => { setAdjustmentMessage(""); aiMutation.mutate(); }} disabled={offline || aiMutation.isPending || adjustmentMutation.isPending || applyAdjustmentMutation.isPending} className="min-h-11 w-full rounded-xl border border-accent px-3 text-sm font-bold text-ink disabled:opacity-50">{aiMutation.isPending ? "در حال آماده‌کردن پیشنهاد…" : "پیشنهاد هوشمند هفته"}</button>
                </div>}
                <ul className="space-y-2">
                  {snapshot.next_week.days.map((day) => {
                    const options = day.eligible_tasks;
                    const current = day.commitment?.task;
                    return (
                      <li key={day.date} className="rounded-xl border border-border bg-surface p-3">
                        <label htmlFor={`weekly-task-${day.date}`} className="mb-1 block text-xs font-bold text-ink-secondary">{dayName(day.date)} · {prettyIso(day.date)}</label>
                        {day.editable ? (
                          <select id={`weekly-task-${day.date}`} name={`weekly-task-${day.date}`} autoComplete="off" value={selectedTasks[day.date] ?? ""} onChange={(event) => {
                            setSelectedTasks((previous) => ({ ...previous, [day.date]: event.target.value }));
                            setAdjustmentDraft(null);
                            setAcceptedAdjustments([]);
                          }} disabled={adjustmentMutation.isPending || applyAdjustmentMutation.isPending} className="min-h-11 w-full rounded-lg border border-border-strong bg-canvas px-3 text-sm text-ink focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus">
                            <option value="">{current ? "بدون تعهد؛ لغو برنامهٔ فعلی" : "بدون انتخاب"}</option>
                            {current && !options.some((task) => task.id === current.id) && <option value={current.id}>{current.title}</option>}
                            {options.map((task) => <option key={task.id} value={task.id}>{task.title}</option>)}
                          </select>
                        ) : (
                          <p className="min-h-11 py-3 text-sm text-ink-muted">{current?.title ?? "این روز گذشته است."}</p>
                        )}
                        {day.suggested_task && day.editable && <p className="mt-2 text-[11px] leading-5 text-ink-muted">پیشنهاد برنامه‌ریز: {day.suggested_task.title} · انتخاب شما فقط با پیش‌نویس و تأیید ذخیره می‌شود.</p>}
                      </li>
                    );
                  })}
                </ul>
                {!adjustmentDraft && <button type="button" onClick={() => { setAdjustmentMessage(""); adjustmentMutation.mutate(); }} disabled={offline || aiMutation.isPending || adjustmentMutation.isPending || applyAdjustmentMutation.isPending || !snapshot.next_week.days.some((day) => day.editable && (selectedTasks[day.date] || day.commitment))} className="min-h-11 w-full rounded-xl border border-accent px-3 text-sm font-bold text-ink disabled:cursor-not-allowed disabled:opacity-50">{adjustmentMutation.isPending ? "در حال آماده‌کردن پیش‌نویس…" : "بازبینی تغییرهای هفتهٔ بعد"}</button>}
                {adjustmentDraft && (
                  <div className="space-y-2 rounded-xl border border-accent bg-accent-soft p-3">
                    <h4 className="text-sm font-bold text-ink">پیش‌نویس تغییرها</h4>
                    <DecisionEvidence decision={adjustmentDraft.decision} acknowledged={acknowledged} onAcknowledge={setAcknowledged} />
                    <p className="text-xs leading-5 text-ink-muted">هر روز را جداگانه می‌توانید از این پیش‌نویس حذف کنید. برای تغییر انتخاب، پیش‌نویس را ببندید و انتخاب را ویرایش کنید.</p>
                    <ul className="space-y-2">
                      {acceptedAdjustments.map((adjustment) => {
                        const day = snapshot.next_week.days.find((entry) => entry.date === adjustment.date);
                        const task = day?.eligible_tasks.find((entry) => entry.id === adjustment.task_id)
                          ?? day?.commitment?.task;
                        return <li key={adjustment.date} className="flex items-start justify-between gap-2 rounded-lg bg-surface p-3 text-xs text-ink">
                          <span>{dayName(adjustment.date)} · {prettyIso(adjustment.date)}: {adjustment.task_id ? task?.title ?? "کار انتخاب‌شده" : "لغو تعهد فعلی"}</span>
                          <button type="button" aria-label={`رد تغییر روز ${prettyIso(adjustment.date)}`} className="min-h-8 shrink-0 rounded border border-border-strong px-2 text-ink-secondary" onClick={() => setAcceptedAdjustments((rows) => rows.filter((row) => row.date !== adjustment.date))}>رد این تغییر</button>
                        </li>;
                      })}
                    </ul>
                    <div className="flex flex-wrap gap-2">
                      <button type="button" onClick={() => applyAdjustmentMutation.mutate()} disabled={offline || applyAdjustmentMutation.isPending || Boolean(adjustmentDraft.decision?.code_blocked) || (requiresDecisionReview(adjustmentDraft.decision) && !acknowledged) || acceptedAdjustments.length === 0} className="min-h-11 rounded-xl bg-accent px-4 text-sm font-bold text-accent-ink disabled:opacity-50">{applyAdjustmentMutation.isPending ? "در حال ذخیره…" : "تأیید تغییرهای باقی‌مانده"}</button>
                      <button type="button" onClick={() => rejectAdjustmentMutation.mutate()} disabled={offline || applyAdjustmentMutation.isPending || rejectAdjustmentMutation.isPending} className="min-h-11 rounded-xl border border-border-strong px-3 text-xs font-bold text-ink-secondary">رد همهٔ تغییرها</button>
                    </div>
                  </div>
                )}
                {adjustmentMessage && <p role="status" className="rounded-xl bg-canvas p-3 text-xs text-ink-secondary">{adjustmentMessage}</p>}
              </section>


              {offline && <p role="status" className="rounded-xl bg-warning-soft p-3 text-xs leading-5 text-warning">برای ذخیرهٔ مرور و برنامهٔ هفتهٔ بعد به اینترنت وصل شوید.</p>}
              {message && <p role="status" className="rounded-xl bg-success-soft p-3 text-sm text-success">{message}</p>}
            </>
          )}
        </div>

        {snapshot && (
          <footer className="flex shrink-0 gap-2 border-t border-border bg-surface p-3">
            <button type="button" onClick={() => mutation.mutate("completed")} disabled={offline || mutation.isPending || query.isError} className="flex min-h-12 flex-1 items-center justify-center gap-2 rounded-xl bg-accent px-3 text-sm font-bold text-accent-ink disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus">
              {mutation.isPending ? <LoaderCircle aria-hidden="true" className="h-4 w-4 animate-spin" /> : <Check aria-hidden="true" className="h-4 w-4" />}
              ذخیرهٔ مرور
            </button>
            <button type="button" onClick={() => mutation.mutate("skipped")} disabled={offline || mutation.isPending || query.isError} className="min-h-12 rounded-xl border border-border-strong px-3 text-xs font-bold text-ink-secondary disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus">
              این بار رد می‌کنم
            </button>
          </footer>
        )}
      </section>
    </div>
  );
}

function Fact({ label, value }: { label: string; value: number }) {
  return <div className="rounded-lg bg-canvas p-3"><dt className="text-xs text-ink-muted">{label}</dt><dd className="mt-1 text-lg font-bold text-ink">{number(value)}</dd></div>;
}

/** Weekly figures and Saturday-first bars; a selected bar lists the tasks behind its count. */
function WeekEvidence({ week, failed, items, onOpenItem }: {
  week: WeekStats | null;
  failed: boolean;
  items: WorkItem[];
  onOpenItem?: (item: WorkItem) => void;
}) {
  const todayIndex = week ? week.days.reduce((last, d, i) => (d.done != null ? i : last), 0) : 0;
  const [picked, setPicked] = useState<number | null>(null);
  if (failed) return <p role="status" className="rounded-xl border border-border px-4 py-3 text-sm text-ink-muted">آمار این هفته بارگذاری نشد.</p>;
  if (!week) return <div className="h-40 animate-pulse rounded-2xl bg-surface-subtle" aria-hidden />;
  const selected = picked ?? todayIndex;
  const max = Math.max(1, ...week.days.map((d) => d.done ?? 0));
  const pct = week.routine_eligible ? Math.round((week.routine_on_time / week.routine_eligible) * 100) : null;
  const day = week.days[selected];
  const byId = new Map(items.map((i) => [i.id, i]));
  const rows = (day?.done_ids ?? []).map((id) => byId.get(id)).filter((i): i is WorkItem => Boolean(i));
  return (
    <section aria-labelledby="week-evidence-title" className="rounded-2xl border border-border bg-surface p-4">
      <h3 id="week-evidence-title" className="text-sm font-bold text-ink">این هفته در عدد</h3>
      <p className="mt-0.5 text-[11px] text-ink-muted">{faDigits(`${isoToJalaliPretty(week.start)} تا ${isoToJalaliPretty(week.end)}`)}</p>
      <dl className={cn("mt-3 grid gap-2 text-center", week.kr_improved == null ? "grid-cols-2" : "grid-cols-3")}>
        <div className="rounded-xl bg-surface-subtle p-2.5">
          <dt className="text-[11px] text-ink-muted">کار انجام‌شده</dt>
          <dd className="mt-0.5 text-xl font-extrabold tabular-nums text-ink">{number(week.total)}</dd>
        </div>
        <div className="rounded-xl bg-surface-subtle p-2.5">
          <dt className="text-[11px] text-ink-muted">نوبت تکراری به‌موقع</dt>
          <dd className="mt-0.5 text-xl font-extrabold tabular-nums text-ink">{pct == null ? "—" : `${number(pct)}٪`}</dd>
          {pct != null && <dd className="text-[10px] text-ink-muted">{number(week.routine_on_time)} از {number(week.routine_eligible)}</dd>}
        </div>
        {week.kr_improved != null && (
          <div className="rounded-xl bg-surface-subtle p-2.5">
            <dt className="text-[11px] text-ink-muted">نتیجهٔ کلیدی رو به رشد</dt>
            <dd className="mt-0.5 text-xl font-extrabold tabular-nums text-ink">{number(week.kr_improved)}</dd>
          </div>
        )}
      </dl>
      <div className="mt-4 grid grid-cols-7 items-end gap-1.5" role="group" aria-label="کارهای انجام‌شده در هر روز">
        {week.days.map((d, i) => {
          const future = d.done == null;
          const h = future ? 0 : Math.max(6, Math.round(((d.done ?? 0) / max) * 64));
          return (
            <button
              key={d.date}
              type="button"
              disabled={future}
              aria-pressed={i === selected}
              aria-label={`${dayName(d.date)} ${faDigits(isoToJalaliPretty(d.date))}: ${future ? "هنوز نیامده" : `${number(d.done ?? 0)} کار`}`}
              onClick={() => setPicked(i)}
              className={cn("flex min-h-[96px] flex-col items-center justify-end gap-1 rounded-xl px-0.5 pb-1 pt-2", i === selected ? "bg-accent-soft" : "hover:bg-surface-subtle", future && "opacity-60")}
            >
              <span className="text-[11px] font-bold tabular-nums text-ink" aria-hidden>{future ? "–" : number(d.done ?? 0)}</span>
              <span aria-hidden className={cn("w-full max-w-[26px] rounded-md", future ? "h-1 border border-dashed border-border-strong" : i === selected ? "bg-accent" : "bg-good")} style={future ? undefined : { height: `${h}px` }} />
              <span className="text-[11px] text-ink-muted" aria-hidden>{dayName(d.date).slice(0, 1)}</span>
            </button>
          );
        })}
      </div>
      {day && day.done != null && (
        <div className="mt-3 border-t border-border pt-3">
          <p className="text-xs font-bold text-ink">{dayName(day.date)} {faDigits(isoToJalaliPretty(day.date))}: {number(day.done ?? 0)} کار</p>
          {rows.length > 0 && (
            <ul className="mt-2 space-y-1">
              {rows.map((it) => (
                <li key={it.id}>
                  <button type="button" onClick={() => onOpenItem?.(it)} className="flex min-h-11 w-full items-center gap-2 rounded-lg px-2 text-start text-sm text-ink hover:bg-surface-subtle">
                    <Check className="h-4 w-4 shrink-0 text-good" aria-hidden />
                    <span className="break-words">{it.title}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </section>
  );
}
