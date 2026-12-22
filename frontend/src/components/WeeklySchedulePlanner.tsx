import { useEffect, useMemo, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { CalendarClock, Check, ChevronDown, LoaderCircle, Plus, Trash2, X } from "lucide-react";
import {
  api,
  type ConfirmedScheduleResponse,
  type ScheduleProposalResponse,
  type SchedulingPreferences,
  type SchedulingWindow,
} from "../api";
import { CreamConfirm } from "./CreamConfirm";

const DAYS = ["دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه", "شنبه", "یکشنبه"];

interface EditableItem {
  task_id: string;
  commitment_id: string | null;
  date: string;
  start: string;
  duration_minutes: number;
}

function requestKey() {
  return globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random()}`;
}

function weekStart(today: string) {
  const day = new Date(`${today}T12:00:00Z`);
  day.setUTCDate(day.getUTCDate() - ((day.getUTCDay() + 1) % 7));
  return day.toISOString().slice(0, 10);
}

function weekDays(start: string) {
  const date = new Date(`${start}T12:00:00Z`);
  return Array.from({ length: 7 }, (_, index) => {
    const current = new Date(date);
    current.setUTCDate(current.getUTCDate() + index);
    return current.toISOString().slice(0, 10);
  });
}

function dayName(iso: string) {
  const sundayFirst = new Date(`${iso}T00:00:00Z`).getUTCDay();
  return DAYS[(sundayFirst + 6) % 7];
}

function emptyPreferences(): SchedulingPreferences {
  return { working_windows: [], protected_windows: [], minimum_focus_minutes: 30, weekly_focus_days: 4 };
}

function friendlyError(error: unknown) {
  const code = error && typeof error === "object" && "code" in error ? String((error as { code?: unknown }).code || "") : "";
  if (code === "calendar_availability_missing") return "ابتدا یک تقویم کاری را وصل و انتخاب کنید.";
  if (code === "calendar_availability_stale") return "همگام‌سازی تقویم کامل یا تازه نیست؛ از تنظیمات تقویم همگام‌سازی را اجرا کنید.";
  if (code === "calendar_mirroring_unavailable") return "تقویم شخصی Planner در تنظیمات تقویم هنوز آماده نیست.";
  if (code === "schedule_inputs_changed") return "تقویم یا کارها تغییر کرده‌اند. برنامهٔ تازه‌ای بسازید.";
  if (code === "schedule_overlap") return "یکی از زمان‌ها با تقویم یا زمان محافظت‌شده تداخل دارد.";
  if (code === "schedule_outside_working_window") return "زمان انتخاب‌شده بیرون از ساعت کاری شماست.";
  if (code === "schedule_no_capacity") return "در بازه‌های آزاد، زمان مناسبی پیدا نشد.";
  if (code === "schedule_task_changed" || code === "schedule_timezone_changed") return "کار یا منطقهٔ زمانی تغییر کرده است. برنامه را دوباره بسازید.";
  return error instanceof Error ? error.message : "ذخیرهٔ برنامه انجام نشد. دوباره تلاش کنید.";
}

function windowsForDay(windows: SchedulingWindow[], weekday: number) {
  return windows.filter((window) => window.weekday === weekday);
}

export function WeeklySchedulePlanner({ today, enabled, offline }: { today: string; enabled: boolean; offline: boolean }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [preferences, setPreferences] = useState<SchedulingPreferences>(emptyPreferences());
  const [savedPreferences, setSavedPreferences] = useState<SchedulingPreferences>(emptyPreferences());
  const [timezoneName, setTimezoneName] = useState("");
  const [proposal, setProposal] = useState<ScheduleProposalResponse | null>(null);
  const [items, setItems] = useState<EditableItem[]>([]);
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [confirmKey, setConfirmKey] = useState("");

  const dirty = JSON.stringify(preferences) !== JSON.stringify(savedPreferences);
  const week = proposal?.proposal.week_start ?? weekStart(today);
  const dates = useMemo(() => weekDays(week), [week]);
  const validDays = useMemo(() => new Set(
    preferences.working_windows.map((window) => window.weekday),
  ), [preferences.working_windows]);
  const tasks = proposal?.proposal.candidate_tasks ?? [];

  useEffect(() => {
    if (!open) return;
    setError("");
    setMsg("");
    setBusy(true);
    api.schedulingPreferences()
      .then((result) => {
        setPreferences(result.preferences);
        setSavedPreferences(result.preferences);
        setTimezoneName(result.timezone);
      })
      .catch((reason) => setError(friendlyError(reason)))
      .finally(() => setBusy(false));
  }, [open]);

  useEffect(() => {
    if (dirty) {
      setProposal(null);
      setItems([]);
    }
  }, [dirty]);

  if (!enabled) return null;

  const mutateWindow = (
    kind: "working_windows" | "protected_windows",
    weekday: number,
    index: number,
    field: "start" | "end",
    value: string,
  ) => {
    setPreferences((current) => {
      const dayWindows = windowsForDay(current[kind], weekday).map((window) => ({ ...window }));
      dayWindows[index] = { ...dayWindows[index], [field]: value };
      return { ...current, [kind]: [...current[kind].filter((window) => window.weekday !== weekday), ...dayWindows] };
    });
  };

  const addWindow = (kind: "working_windows" | "protected_windows", weekday: number) => {
    setPreferences((current) => {
      const sameDay = windowsForDay(current[kind], weekday);
      let start = kind === "working_windows" ? "09:00" : "12:00";
      let end = kind === "working_windows" ? "17:00" : "13:00";
      if (sameDay.length) {
        const latest = [...sameDay].sort((a, b) => a.end.localeCompare(b.end)).at(-1)!;
        start = latest.end;
        const hour = Number(start.slice(0, 2));
        end = `${String(Math.min(23, hour + 1)).padStart(2, "0")}:${start.slice(3)}`;
      }
      return { ...current, [kind]: [...current[kind], { weekday, start, end }] };
    });
    setProposal(null);
    setItems([]);
  };

  const removeWindow = (kind: "working_windows" | "protected_windows", weekday: number, index: number) => {
    setPreferences((current) => {
      const dayWindows = windowsForDay(current[kind], weekday).filter((_, row) => row !== index);
      return { ...current, [kind]: [...current[kind].filter((window) => window.weekday !== weekday), ...dayWindows] };
    });
    setProposal(null);
    setItems([]);
  };

  const save = async () => {
    setBusy(true);
    setError("");
    setMsg("");
    try {
      const result = await api.saveSchedulingPreferences(preferences);
      setPreferences(result.preferences);
      setSavedPreferences(result.preferences);
      setProposal(null);
      setItems([]);
      setMsg("ساعت‌های برنامه‌ریزی ذخیره شد.");
    } catch (reason) {
      setError(friendlyError(reason));
    } finally {
      setBusy(false);
    }
  };

  const generate = async () => {
    setBusy(true);
    setError("");
    setMsg("");
    try {
      const result = await api.createScheduleProposal(weekStart(today));
      setProposal(result);
      setItems(result.proposal.items.map((item) => ({
        task_id: item.task_id,
        commitment_id: item.commitment_id,
        date: item.date,
        start: item.start,
        duration_minutes: item.duration_minutes,
      })));
    } catch (reason) {
      setError(friendlyError(reason));
    } finally {
      setBusy(false);
    }
  };

  const updateItem = (index: number, patch: Partial<EditableItem>) => {
    // A changed batch must not reuse the idempotency key from the prior payload.
    setConfirmKey("");
    setItems((current) => current.map((item, row) => row === index ? { ...item, ...patch } : item));
  };

  const confirm = async () => {
    if (!proposal || busy || items.length === 0) return;
    setBusy(true);
    setError("");
    try {
      const result: ConfirmedScheduleResponse = await api.confirmScheduleProposal(proposal.id, {
        idempotency_key: confirmKey,
        items,
      });
      const pending = result.items.filter((item) => item.calendar_sync === "pending").length;
      setProposal(null);
      setItems([]);
      setConfirmOpen(false);
      setOpen(false);
      setMsg(pending
        ? `برنامه در Planner ثبت شد؛ همگام‌سازی ${new Intl.NumberFormat("fa-IR").format(pending)} بازه با تقویم در صف است.`
        : "برنامه در Planner ثبت شد.");
      await Promise.all([
        qc.invalidateQueries({ queryKey: ["planning-today"] }),
        qc.invalidateQueries({ queryKey: ["commitments"] }),
        qc.invalidateQueries({ queryKey: ["focus-blocks"] }),
      ]);
    } catch (reason) {
      setError(friendlyError(reason));
      // Keep the same confirmation and key visible. If the request reached the
      // server but its response was lost, retrying this exact batch is safe.
    } finally {
      setBusy(false);
    }
  };

  const candidates = tasks.filter((task) => task.estimated_minutes === null || task.estimated_minutes >= preferences.minimum_focus_minutes);
  const confirmPreview = items.map((item) => {
    const task = tasks.find((row) => row.id === item.task_id);
    return { label: task?.title || "کار", value: `${dayName(item.date)} ${item.date} · ${item.start} · ${item.duration_minutes} دقیقه` };
  });

  return (
    <>
      <section className="card-glass rounded-2xl border border-border p-4" aria-labelledby="weekly-schedule-title">
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-2 text-accent">
            <CalendarClock aria-hidden="true" className="h-5 w-5" />
            <h3 id="weekly-schedule-title" className="text-sm font-bold text-ink">برنامه‌ریزی تأییدی هفته</h3>
          </div>
          <button type="button" disabled={offline} onClick={() => setOpen(true)} className="min-h-11 rounded-xl border border-border-strong px-3 text-xs font-bold text-accent disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus">
            تنظیم و پیشنهاد
            <ChevronDown aria-hidden="true" className="mr-1 inline h-4 w-4" />
          </button>
        </div>
        <p className="mt-2 text-xs leading-5 text-ink-muted">بازه‌ها فقط پس از بازبینی و تأیید شما به تعهد و FocusBlock تبدیل می‌شوند. Quiet Hours روی زمان‌بندی اثر ندارد.</p>
        {offline && <p className="mt-2 text-xs text-warning" role="status">برای بررسی تقویم و ثبت برنامه، اتصال اینترنت لازم است.</p>}
        {msg && <p className="mt-2 text-xs text-success" role="status">{msg}</p>}
        {error && <p className="mt-2 text-xs text-danger" role="alert">{error}</p>}
      </section>

      {open && (
        <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/85 p-2 pt-[max(.5rem,env(safe-area-inset-top))] backdrop-blur-sm sm:items-center sm:p-4" dir="rtl">
          <section role="dialog" aria-modal="true" aria-labelledby="schedule-dialog-title" className="flex max-h-[92dvh] w-full max-w-[480px] flex-col overflow-hidden rounded-2xl border border-border-strong bg-surface shadow-2xl">
            <header className="flex items-center justify-between border-b border-border px-4 py-3">
              <div>
                <h2 id="schedule-dialog-title" className="font-bold text-ink">تنظیم ساعت و برنامهٔ هفته</h2>
                <p className="mt-1 text-xs text-ink-muted">منطقهٔ زمانی: {proposal?.proposal.timezone || timezoneName || "حساب"}</p>
              </div>
              <button type="button" onClick={() => setOpen(false)} aria-label="بستن برنامه‌ریزی" className="grid h-11 w-11 place-items-center rounded-xl text-ink-secondary hover:bg-surface-hover focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus"><X aria-hidden="true" className="h-5 w-5" /></button>
            </header>
            <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4">
              {busy && !preferences.working_windows.length && <p role="status" className="text-sm text-ink-muted"><LoaderCircle className="ml-2 inline h-4 w-4 animate-spin" />در حال بارگذاری تنظیمات…</p>}
              <div className="rounded-xl border border-border bg-canvas p-3">
                <div className="flex items-start justify-between gap-3">
                  <div>
                    <h3 className="text-sm font-bold text-ink">ساعت کاری هفتگی</h3>
                    <p className="mt-1 text-xs leading-5 text-ink-muted">برای هر روز یک یا چند بازه بسازید. خارج از این بازه‌ها هیچ FocusBlock پیشنهاد نمی‌شود.</p>
                  </div>
                  <label className="shrink-0 text-xs text-ink-muted">حداقل تمرکز
                    <select aria-label="حداقل زمان تمرکز" value={preferences.minimum_focus_minutes} onChange={(event) => setPreferences((current) => ({ ...current, minimum_focus_minutes: Number(event.target.value) }))} className="mt-1 block min-h-10 rounded-lg border border-border-strong bg-surface px-2 text-ink">
                      {[15, 25, 30, 45, 60, 90].map((minutes) => <option key={minutes} value={minutes}>{minutes} دقیقه</option>)}
                    </select>
                  </label>
                </div>
                <label className="mt-3 block text-xs text-ink-muted">تعداد روزهای تمرکز پیشنهادی
                  <select aria-label="تعداد روزهای تمرکز هفته" value={preferences.weekly_focus_days} onChange={(event) => setPreferences((current) => ({ ...current, weekly_focus_days: Number(event.target.value) }))} className="mt-1 min-h-10 w-full rounded-lg border border-border-strong bg-surface px-3 text-ink">
                    {[1, 2, 3, 4, 5, 6, 7].map((count) => <option key={count} value={count}>{count} روز</option>)}
                  </select>
                </label>
                <div className="mt-3 space-y-2">
                  {DAYS.map((label, index) => {
                    const weekday = index === 5 ? 6 : index === 6 ? 7 : index + 1;
                    const work = windowsForDay(preferences.working_windows, weekday);
                    const protectedTimes = windowsForDay(preferences.protected_windows, weekday);
                    return (
                      <div key={weekday} className="rounded-lg border border-border p-2.5">
                        <h4 className="mb-2 text-xs font-bold text-ink">{label}</h4>
                        {work.map((window, row) => (
                          <div key={`work-${weekday}-${row}`} className="mb-2 grid grid-cols-[1fr_1fr_auto] items-center gap-2">
                            <input aria-label={`${label} شروع ساعت کاری ${row + 1}`} type="time" value={window.start} onChange={(event) => mutateWindow("working_windows", weekday, row, "start", event.target.value)} className="min-h-10 min-w-0 rounded-lg border border-border-strong bg-surface px-2 text-center text-sm text-ink" />
                            <input aria-label={`${label} پایان ساعت کاری ${row + 1}`} type="time" value={window.end} onChange={(event) => mutateWindow("working_windows", weekday, row, "end", event.target.value)} className="min-h-10 min-w-0 rounded-lg border border-border-strong bg-surface px-2 text-center text-sm text-ink" />
                            <button type="button" onClick={() => removeWindow("working_windows", weekday, row)} aria-label={`حذف ساعت کاری ${label}`} className="grid h-10 w-10 place-items-center rounded-lg text-ink-muted hover:bg-surface-hover"><Trash2 aria-hidden="true" className="h-4 w-4" /></button>
                          </div>
                        ))}
                        <div className="flex flex-wrap gap-2">
                          <button type="button" onClick={() => addWindow("working_windows", weekday)} className="min-h-10 rounded-lg border border-border px-2.5 text-[11px] font-bold text-accent"><Plus aria-hidden="true" className="ml-1 inline h-3.5 w-3.5" />ساعت کاری</button>
                          <button type="button" onClick={() => addWindow("protected_windows", weekday)} className="min-h-10 rounded-lg border border-border px-2.5 text-[11px] font-bold text-ink-secondary"><Plus aria-hidden="true" className="ml-1 inline h-3.5 w-3.5" />زمان محافظت‌شده</button>
                        </div>
                        {protectedTimes.length > 0 && <p className="mt-2 text-[11px] font-bold text-warning">زمان‌های محافظت‌شده</p>}
                        {protectedTimes.map((window, row) => (
                          <div key={`protected-${weekday}-${row}`} className="mt-1 grid grid-cols-[1fr_1fr_auto] items-center gap-2">
                            <input aria-label={`${label} شروع زمان محافظت‌شده ${row + 1}`} type="time" value={window.start} onChange={(event) => mutateWindow("protected_windows", weekday, row, "start", event.target.value)} className="min-h-10 min-w-0 rounded-lg border border-border-strong bg-surface px-2 text-center text-sm text-ink" />
                            <input aria-label={`${label} پایان زمان محافظت‌شده ${row + 1}`} type="time" value={window.end} onChange={(event) => mutateWindow("protected_windows", weekday, row, "end", event.target.value)} className="min-h-10 min-w-0 rounded-lg border border-border-strong bg-surface px-2 text-center text-sm text-ink" />
                            <button type="button" onClick={() => removeWindow("protected_windows", weekday, row)} aria-label={`حذف زمان محافظت‌شده ${label}`} className="grid h-10 w-10 place-items-center rounded-lg text-ink-muted hover:bg-surface-hover"><Trash2 aria-hidden="true" className="h-4 w-4" /></button>
                          </div>
                        ))}
                      </div>
                    );
                  })}
                </div>
                <p className="mt-3 text-[11px] leading-5 text-ink-muted">Quiet Hours فقط ارسال یادآوری را محدود می‌کند. زمان محافظت‌شده را جداگانه در همین‌جا وارد کنید.</p>
              </div>

              {proposal && <section aria-labelledby="schedule-proposal-title" className="space-y-3">
                <div className="flex items-center justify-between gap-2">
                  <div>
                    <h3 id="schedule-proposal-title" className="text-sm font-bold text-ink">پیشنهاد هفته از {proposal.proposal.week_start}</h3>
                    <p className="mt-1 text-xs text-ink-muted">تا {proposal.proposal.week_end} · دسترسی تقویم تازه بررسی شده</p>
                  </div>
                  <button type="button" onClick={() => { setProposal(null); setItems([]); }} className="min-h-10 px-2 text-xs text-ink-muted underline">بستن پیش‌نویس</button>
                </div>
                {proposal.proposal.existing_blocks.length > 0 && <div className="rounded-xl border border-border bg-canvas p-3">
                  <h4 className="text-xs font-bold text-ink-secondary">بازه‌های ثبت‌شدهٔ این هفته</h4>
                  <ul className="mt-2 space-y-2">
                    {proposal.proposal.existing_blocks.map((block) => <li key={block.id} className="rounded-lg border border-border px-3 py-2 text-xs text-ink-secondary">
                      <span className="font-bold text-ink">{block.title}</span>
                      <span className="mt-1 block text-ink-muted">{dayName(block.start.slice(0, 10))} · {block.start.slice(11, 16)}–{block.end.slice(11, 16)}</span>
                    </li>)}
                  </ul>
                </div>}
                {proposal.proposal.status === "no_capacity" ? (
                  <p className="rounded-xl border border-warning/60 bg-warning-soft p-3 text-sm text-warning" role="status">در بازه‌های آزاد زمانی برای تمرکز پیدا نشد. ساعت‌های کاری یا تقویم را بررسی کنید.</p>
                ) : items.length ? items.map((item, index) => {
                  const task = tasks.find((row) => row.id === item.task_id);
                  const eligible = candidates.filter((candidate) => candidate.id === item.task_id || !items.some((other, otherIndex) => otherIndex !== index && other.task_id === candidate.id));
                  return (
                    <article key={`${item.commitment_id || "new"}-${index}`} className="rounded-xl border border-border bg-canvas p-3">
                      <div className="flex items-center justify-between gap-2">
                        <p className="text-xs font-bold text-accent">{item.commitment_id ? "تعهد موجود" : "پیشنهاد قابل ویرایش"}</p>
                        {!item.commitment_id && <button type="button" onClick={() => setItems((current) => current.filter((_, row) => row !== index))} aria-label="حذف این کار از پیشنهاد" className="grid h-10 w-10 place-items-center rounded-lg text-ink-muted hover:bg-surface-hover"><Trash2 aria-hidden="true" className="h-4 w-4" /></button>}
                      </div>
                      <label className="mt-2 block text-xs text-ink-muted">کار
                        <select aria-label="کار برنامه‌ریزی‌شده" disabled={Boolean(item.commitment_id)} value={item.task_id} onChange={(event) => {
                          const next = candidates.find((candidate) => candidate.id === event.target.value);
                          updateItem(index, { task_id: event.target.value, duration_minutes: Math.min(item.duration_minutes, next?.estimated_minutes ?? 240) });
                        }} className="mt-1 min-h-11 w-full rounded-lg border border-border-strong bg-surface px-3 text-sm text-ink disabled:opacity-60">
                          {eligible.map((candidate) => <option key={candidate.id} value={candidate.id}>{candidate.title}</option>)}
                        </select>
                      </label>
                      <div className="mt-2 grid grid-cols-2 gap-2">
                        <label className="text-xs text-ink-muted">روز
                          <select aria-label="روز برنامه‌ریزی‌شده" disabled={Boolean(item.commitment_id)} value={item.date} onChange={(event) => updateItem(index, { date: event.target.value })} className="mt-1 min-h-11 w-full rounded-lg border border-border-strong bg-surface px-2 text-sm text-ink disabled:opacity-60">
                            {dates.filter((date) => date >= today && validDays.has(new Date(`${date}T12:00:00Z`).getUTCDay() || 7)).map((date) => <option key={date} value={date}>{dayName(date)} · {date}</option>)}
                          </select>
                        </label>
                        <label className="text-xs text-ink-muted">شروع
                          <input aria-label="زمان شروع FocusBlock" type="time" step={900} value={item.start} onChange={(event) => updateItem(index, { start: event.target.value })} className="mt-1 min-h-11 w-full rounded-lg border border-border-strong bg-surface px-2 text-center text-sm text-ink" />
                        </label>
                      </div>
                      <label className="mt-2 block text-xs text-ink-muted">مدت (دقیقه)
                        <input aria-label="مدت FocusBlock" type="number" min={preferences.minimum_focus_minutes} max={task?.estimated_minutes ?? 240} step={15} value={item.duration_minutes} onChange={(event) => updateItem(index, { duration_minutes: Number(event.target.value) })} className="mt-1 min-h-11 w-full rounded-lg border border-border-strong bg-surface px-3 text-sm text-ink" />
                      </label>
                      {task?.estimated_minutes && <p className="mt-1 text-[11px] text-ink-muted">برآورد ثبت‌شدهٔ کار: {task.estimated_minutes} دقیقه</p>}
                    </article>
                  );
                }) : <p className="rounded-xl border border-border p-3 text-sm text-ink-muted">همهٔ پیشنهادها را از برنامه حذف کرده‌اید.</p>}
                {proposal.proposal.no_capacity_days.length > 0 && <p className="text-xs leading-5 text-ink-muted">برای بعضی روزها بازهٔ آزاد کافی نبود: {proposal.proposal.no_capacity_days.map(dayName).join("، ")}</p>}
              </section>}
              {error && <p role="alert" className="rounded-xl border border-danger/60 bg-danger-soft p-3 text-sm text-danger">{error}</p>}
              {msg && <p role="status" className="text-sm text-success">{msg}</p>}
            </div>
            <footer className="grid grid-cols-2 gap-2 border-t border-border bg-canvas p-3">
              <button type="button" disabled={busy || offline || !dirty} onClick={() => void save()} className="min-h-11 rounded-xl border border-border-strong px-2 text-xs font-bold text-ink disabled:opacity-45">{busy ? "در حال ذخیره…" : "ذخیرهٔ ساعت‌ها"}</button>
              <button type="button" disabled={busy || offline || dirty || !preferences.working_windows.length} onClick={() => void generate()} className="min-h-11 rounded-xl bg-accent px-2 text-xs font-bold text-accent-ink disabled:opacity-45">{busy ? "در حال بررسی…" : "پیشنهاد برنامه"}</button>
              {proposal?.proposal.status === "ready" && items.length > 0 && <button type="button" disabled={busy || dirty} onClick={() => { if (!confirmKey) setConfirmKey(requestKey()); setConfirmOpen(true); }} className="col-span-2 min-h-12 rounded-xl bg-accent px-3 text-sm font-bold text-accent-ink disabled:opacity-45"><Check aria-hidden="true" className="ml-1 inline h-4 w-4" />بازبینی و تأیید {items.length} بازه</button>}
            </footer>
          </section>
        </div>
      )}

      {confirmOpen && proposal && <CreamConfirm
        title="تأیید برنامهٔ هفته"
        subtitle="با تأیید، تعهدها و FocusBlockها در Planner ثبت می‌شوند. همگام‌سازی تقویم جداگانه در صف قرار می‌گیرد."
        fields={[
          { label: "بازهٔ هفته", value: `${proposal.proposal.week_start} تا ${proposal.proposal.week_end}` },
          { label: "تعداد کارها", value: String(items.length) },
          { label: "منطقهٔ زمانی", value: proposal.proposal.timezone },
        ]}
        extras={<div className="max-h-40 overflow-y-auto rounded-xl bg-surface p-2 text-sm">{confirmPreview.map((row, index) => <p key={`${row.label}-${index}`} className="border-b border-border py-2 last:border-0"><strong>{row.label}</strong><br />{row.value}</p>)}</div>}
        onCancel={() => setConfirmOpen(false)}
        onConfirm={() => void confirm()}
        confirmLabel={busy ? "در حال ثبت…" : "ثبت برنامه"}
      />}
    </>
  );
}
