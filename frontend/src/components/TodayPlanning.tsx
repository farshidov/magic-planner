import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Check, ChevronDown, ChevronUp, Play, RotateCcw } from "lucide-react";
import { LookIcon, statusLook } from "../statusStyle";
import { api, type PlanningTask, type PlanningTodaySnapshot } from "../api";
import { prettyIso, faDigits } from "../jalali";
import { WeeklySchedulePlanner } from "./WeeklySchedulePlanner";

interface Props {
  data?: PlanningTodaySnapshot;
  loading: boolean;
  failed: boolean;
  offline: boolean;
  confirmedSchedulingEnabled?: boolean;
  onRetry: () => void;
  onOpenTask: (id: string) => void;
  onDone: (task: PlanningTask) => void;
  onDefer: (task: PlanningTask) => void;
  onQueueCommitment: (task: PlanningTask, day: string, expectedCommitmentId: string | null) => boolean;
  onMove: (task: PlanningTask, delta: number, orderedTasks: PlanningTask[]) => void;
  onGoTree: () => void;
}

function key() {
  return crypto.randomUUID();
}

function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : "ذخیره نشد. دوباره تلاش کنید.";
}

function errorCode(error: unknown) {
  return typeof error === "object" && error && "code" in error
    ? String((error as { code?: unknown }).code ?? "")
    : "";
}

function TaskAction({
  task,
  onOpen,
  onDone,
  onDefer,
  disabled = false,
  defer = false,
  onMove,
  moveUpDisabled = false,
  moveDownDisabled = false,
}: {
  task: PlanningTask;
  onOpen: () => void;
  onDone: (task: PlanningTask) => void;
  onDefer?: (task: PlanningTask) => void;
  disabled?: boolean;
  defer?: boolean;
  onMove?: (delta: number) => void;
  moveUpDisabled?: boolean;
  moveDownDisabled?: boolean;
}) {
  const metric = task.okr_level === "key_result";
  return (
    <li className="min-w-0 rounded-xl border border-border bg-surface px-3 py-2.5">
    <div className="flex items-center gap-2">
      <button
        type="button"
        onClick={metric ? onOpen : () => onDone(task)}
        disabled={disabled && !metric}
        aria-label={metric ? `به‌روزرسانی عدد: ${task.title}` : `انجام شد: ${task.title}`}
        className="grid h-11 w-11 shrink-0 place-items-center rounded-lg text-ink-muted hover:text-success disabled:cursor-not-allowed disabled:opacity-40 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-focus"
      >
        {metric ? <span className="text-xs font-bold text-info">عدد</span> : <LookIcon look={statusLook(task.status)} />}
      </button>
      <button
        type="button"
        onClick={onOpen}
        className="min-h-11 min-w-0 flex-1 break-words text-right text-sm font-bold text-ink focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-focus"
      >
        {task.title}
        {task.due_on && <span className="mt-1 block text-xs font-medium text-warning">موعد {faDigits(prettyIso(task.due_on))}</span>}
      </button>
      {defer && onDefer && (
        <button
          type="button"
          onClick={() => onDefer(task)}
          disabled={disabled || metric}
          className="min-h-11 shrink-0 rounded-lg px-2 text-xs font-bold text-ink-secondary hover:bg-surface-hover disabled:cursor-not-allowed disabled:opacity-40 focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus"
        >
          بعد
        </button>
      )}
    </div>
    {onMove && <div className="mt-1 flex justify-end gap-1 border-t border-border/70 pt-1">
      <button type="button" onClick={() => onMove(-1)} disabled={moveUpDisabled} aria-label={`بالاتر بردن: ${task.title}`} className="flex min-h-11 items-center gap-1 rounded-lg px-2 text-xs font-bold text-ink-muted hover:bg-surface-hover disabled:opacity-30 focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus">
        <ChevronUp aria-hidden="true" className="h-4 w-4" /> بالاتر
      </button>
      <button type="button" onClick={() => onMove(1)} disabled={moveDownDisabled} aria-label={`پایین‌تر بردن: ${task.title}`} className="flex min-h-11 items-center gap-1 rounded-lg px-2 text-xs font-bold text-ink-muted hover:bg-surface-hover disabled:opacity-30 focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus">
        <ChevronDown aria-hidden="true" className="h-4 w-4" /> پایین‌تر
      </button>
    </div>}
    </li>
  );
}

export function TodayPlanning({
  data,
  loading,
  failed,
  offline,
  confirmedSchedulingEnabled = false,
  onRetry,
  onOpenTask,
  onDone,
  onDefer,
  onQueueCommitment,
  onMove,
  onGoTree,
}: Props) {
  const qc = useQueryClient();
  const [showAlternatives, setShowAlternatives] = useState(false);
  const [showAllMustDo, setShowAllMustDo] = useState(false);
  const [message, setMessage] = useState("");
  const day = data?.date ?? "";
  const alternativesQ = useQuery({
    queryKey: ["planning-today", day, "alternatives"],
    queryFn: () => api.planningToday(day, { alternatives: true }),
    enabled: Boolean(showAlternatives && day),
    retry: false,
  });
  const allMustDoQ = useQuery({
    queryKey: ["planning-today", day, "all-must-do"],
    queryFn: () => api.planningToday(day, { allMustDo: true }),
    enabled: Boolean(showAllMustDo && day),
    retry: false,
  });
  const afterWrite = async (copy: string) => {
    setMessage(copy);
    setShowAlternatives(false);
    await qc.invalidateQueries({ queryKey: ["planning-today", day] });
    await qc.invalidateQueries({ queryKey: ["commitments"] });
    await qc.invalidateQueries({ queryKey: ["today"] });
    await qc.invalidateQueries({ queryKey: ["items"] });
  };
  const start = useMutation({
    mutationFn: () => {
      if (!data?.must_win.task || !day) throw new Error("فعلاً «مهم‌ترین کار امروز» در دسترس نیست.");
      return api.startCommitment({
        task_id: data.must_win.task.id,
        date: day,
        expected_commitment_id: data.must_win.commitment?.id ?? null,
        source: data.must_win.commitment?.source ?? "daily_recommendation",
        idempotency_key: key(),
      });
    },
    onSuccess: () => afterWrite("شروع ثبت شد."),
    onError: async (error) => {
      setMessage(errorCode(error) === "stale_revision" ? "وضعیت هم‌زمان تغییر کرد؛ دوباره بارگذاری کنید." : errorMessage(error));
      await qc.invalidateQueries({ queryKey: ["planning-today", day] });
    },
  });
  const select = useMutation({
    mutationFn: (taskId: string) => {
      if (!day) throw new Error("تاریخ امروز هنوز آماده نیست.");
      return api.setCommitment({
        task_id: taskId,
        date: day,
        expected_commitment_id: data?.must_win.commitment?.id ?? null,
        source: "daily_recommendation",
        idempotency_key: key(),
      });
    },
    onSuccess: () => afterWrite("Must Win تغییر کرد."),
    onError: async (error) => {
      setMessage(errorCode(error) === "stale_revision" ? "وضعیت هم‌زمان تغییر کرد؛ دوباره بارگذاری کنید." : errorMessage(error));
      await qc.invalidateQueries({ queryKey: ["planning-today", day] });
    },
  });

  if (loading) {
    return <div className="card-glass rounded-2xl p-5 text-sm text-ink-muted" role="status" aria-busy="true">برنامه امروز در حال بارگذاری…</div>;
  }
  if (failed && !data) {
    return (
      <section className="card-glass rounded-2xl border border-danger/50 p-4" aria-labelledby="planning-error-title">
        <h3 id="planning-error-title" className="font-bold text-danger">برنامه امروز بارگذاری نشد</h3>
        <p className="mt-1 text-sm text-ink-secondary">اتصال را بررسی کنید و دوباره تلاش کنید.</p>
        <button type="button" onClick={onRetry} className="mt-3 min-h-11 rounded-xl border border-border-strong px-4 text-sm font-bold text-ink focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus">
          <RotateCcw aria-hidden="true" className="ml-2 inline h-4 w-4" />تلاش دوباره
        </button>
      </section>
    );
  }
  if (!data) return null;

  const win = data.must_win;
  const task = win.task;
  const active = win.commitment?.status === "active";
  const working = start.isPending || select.isPending;
  const mustDoItems = showAllMustDo && allMustDoQ.data ? allMustDoQ.data.must_do : data.must_do;
  const alternatives = alternativesQ.data?.alternatives ?? [];
  const provisional = Boolean(win.commitment?.id.startsWith("local:"));

  const startToday = () => {
    setMessage("");
    if (offline && task && day) {
      if (onQueueCommitment(task, day, win.commitment?.id.startsWith("local:") ? null : win.commitment?.id ?? null)) {
        setMessage("شروع به‌صورت موقت ثبت شد و سرور پس از اتصال آن را بررسی می‌کند.");
      }
      return;
    }
    start.mutate();
  };

  return (
    <div className="space-y-3">
      <WeeklySchedulePlanner today={day} enabled={confirmedSchedulingEnabled} offline={offline} />
      {offline && <p className="rounded-xl bg-warning-soft px-3 py-2 text-xs text-warning" role="status">آفلاین هستید؛ آخرین برنامه ذخیره‌شده نمایش داده می‌شود. تغییر برنامه هنگام اتصال انجام می‌شود.</p>}
      {failed && data && <p className="text-xs text-warning" role="status">آخرین برنامه ذخیره‌شده نمایش داده می‌شود.</p>}

      <section id="must-win-card" className="card-glass scroll-mt-4 rounded-2xl border border-accent/45 p-4" aria-labelledby="must-win-title">
        <div className="flex items-center gap-2 text-accent">
          <span className="grid h-8 w-8 place-items-center rounded-lg bg-accent"><Play aria-hidden="true" className="h-4 w-4" /></span>
          <h3 id="must-win-title" className="text-sm font-bold">تعهد اصلی امروز</h3>
        </div>
        {task ? (
          <>
            <button type="button" onClick={() => onOpenTask(task.id)} className="mt-3 min-h-11 w-full break-words text-right text-base font-bold leading-6 text-ink focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus">
              {task.title}
            </button>
            {win.reasons.length > 0 && <p className="mt-1 text-sm leading-6 text-ink-secondary">{win.reasons.join(" · ")}</p>}
            {win.commitment && <p className="mt-1 text-xs text-ink-muted">{provisional ? "در انتظار همگام‌سازی · شروع موقت" : win.commitment.status === "active" ? "در حال انجام" : "برای امروز ثبت شده"}</p>}
            <div className="mt-4 flex flex-wrap gap-2">
              <button
                type="button"
                onClick={startToday}
                disabled={working || active}
                className="min-h-11 rounded-xl bg-accent px-4 text-sm font-bold text-accent-ink hover:bg-accent-hover disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus"
              >
                {active ? <><Check aria-hidden="true" className="ml-1 inline h-4 w-4" />{provisional ? "شروع موقت" : "در حال انجام"}</> : working ? "در حال ثبت…" : "شروع"}
              </button>
              <button
                type="button"
                onClick={() => { setMessage(""); setShowAlternatives((value) => !value); }}
                disabled={offline || working}
                aria-expanded={showAlternatives}
                className="min-h-11 rounded-xl border border-border-strong px-4 text-sm font-bold text-ink hover:bg-surface-hover disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus"
              >
                تغییر <ArrowLeft aria-hidden="true" className="mr-1 inline h-4 w-4" />
              </button>
            </div>
          </>
        ) : (
          <div className="mt-3">
            <p className="text-sm leading-6 text-ink-secondary">فعلاً کار راهبردی فعالی برای پیشنهاد ندارید.</p>
            <button type="button" onClick={onGoTree} className="mt-2 min-h-11 rounded-xl border border-border-strong px-3 text-sm font-bold text-accent focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus">
              رفتن به سلسله‌مراتب <ArrowLeft aria-hidden="true" className="mr-1 inline h-4 w-4" />
            </button>
          </div>
        )}
        {showAlternatives && (
          <div className="mt-4 border-t border-border pt-3">
            <h4 className="text-xs font-bold text-ink-muted">گزینه‌های دیگر</h4>
            {alternativesQ.isPending ? (
              <p className="mt-2 text-sm text-ink-muted" role="status">در حال بارگذاری…</p>
            ) : alternativesQ.isError ? (
              <div className="mt-2 flex items-center justify-between gap-2 text-sm text-danger" role="alert">
                <span>گزینه‌ها بارگذاری نشد.</span>
                <button type="button" onClick={() => void alternativesQ.refetch()} className="min-h-11 px-2 font-bold underline">تلاش دوباره</button>
              </div>
            ) : alternatives.length ? (
              <ul className="mt-2 space-y-2">
                {alternatives.map((alternative) => (
                  <li key={alternative.task.id} className="rounded-xl border border-border bg-surface p-3">
                    <button type="button" onClick={() => onOpenTask(alternative.task.id)} className="min-h-11 w-full break-words text-right text-sm font-bold text-ink focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus">
                      {alternative.task.title}
                    </button>
                    <p className="mt-1 text-xs leading-5 text-ink-muted">{alternative.reasons.join(" · ")}</p>
                    <button type="button" disabled={working || offline} onClick={() => select.mutate(alternative.task.id)} className="mt-2 min-h-11 rounded-lg px-3 text-xs font-bold text-accent hover:bg-surface-hover disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus">
                      انتخاب این کار
                    </button>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="mt-2 text-sm text-ink-muted">گزینه دیگری پیدا نشد.</p>
            )}
          </div>
        )}
      </section>

      <section aria-labelledby="must-do-title" className="card-glass rounded-2xl border border-border p-4">
        <div className="flex items-center justify-between gap-3">
          <h3 id="must-do-title" className="text-sm font-bold text-ink">کارهای ضروری</h3>
          <span className="text-xs text-ink-muted">موعد، فوریت یا انتخاب شما</span>
        </div>
        {mustDoItems.length ? (
          <ul className="mt-3 space-y-2">
            {mustDoItems.map((item, index) => (
              <TaskAction key={item.id} task={item} onOpen={() => onOpenTask(item.id)} onDone={onDone} onDefer={onDefer} onMove={(delta) => onMove(item, delta, mustDoItems)} moveUpDisabled={index === 0} moveDownDisabled={index === mustDoItems.length - 1} defer />
            ))}
          </ul>
        ) : (
          <p className="mt-2 text-sm text-ink-muted">کار ضروری ثبت‌شده‌ای برای امروز نیست.</p>
        )}
        {data.must_do_overflow > 0 && (
          <button
            type="button"
            aria-expanded={showAllMustDo}
            onClick={() => setShowAllMustDo((value) => !value)}
            className="mt-3 flex min-h-11 items-center gap-1 rounded-lg px-2 text-sm font-bold text-accent hover:bg-surface-hover focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus"
          >
            {showAllMustDo ? "بستن فهرست" : `نمایش ${data.must_do_overflow} کار ضروری دیگر`}
            {showAllMustDo ? <ChevronUp aria-hidden="true" className="h-4 w-4" /> : <ChevronDown aria-hidden="true" className="h-4 w-4" />}
          </button>
        )}
        {showAllMustDo && allMustDoQ.isPending && <p className="mt-2 text-xs text-ink-muted" role="status">در حال بارگذاری…</p>}
        {showAllMustDo && allMustDoQ.isError && (
          <button type="button" onClick={() => void allMustDoQ.refetch()} className="mt-2 min-h-11 text-sm font-bold text-danger underline">بارگذاری دوبارهٔ کارها</button>
        )}
      </section>

      <section aria-labelledby="other-title" className="space-y-2">
        <div className="flex items-center justify-between px-1">
          <h3 id="other-title" className="text-sm font-bold text-ink">سایر کارهای امروز</h3>
          <span className="text-xs text-ink-muted">{data.other.length}</span>
        </div>
        {data.other.length ? (
          <ul className="space-y-2">
            {data.other.map((item, index) => (
              <TaskAction key={item.id} task={item} onOpen={() => onOpenTask(item.id)} onDone={onDone} onDefer={onDefer} onMove={(delta) => onMove(item, delta, data.other)} moveUpDisabled={index === 0} moveDownDisabled={index === data.other.length - 1} defer />
            ))}
          </ul>
        ) : (
          <p className="card-glass rounded-xl p-4 text-sm text-ink-muted">کار دیگری برای امروز نیست. می‌توانید کار تازه‌ای ضبط کنید.</p>
        )}
      </section>

      {message && <p className="rounded-xl bg-surface px-3 py-2 text-sm text-ink" role="status" aria-live="polite">{message}</p>}
    </div>
  );
}
