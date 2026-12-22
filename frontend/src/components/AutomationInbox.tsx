import { useState } from "react";
import { formatInstant } from "../timezone";
import { Check, ChevronDown, ChevronUp, RotateCcw, X } from "lucide-react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { personalApi, type AutomationBatchDetail } from "../personal";

export function AutomationInbox({ offline = false, onChanged }: { offline?: boolean; onChanged?: () => void }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [details, setDetails] = useState<AutomationBatchDetail | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const questions = useQuery({ queryKey: ["automation-questions"], queryFn: personalApi.questions, enabled: open && !offline, retry: false, refetchInterval: open ? 30_000 : false });
  const batches = useQuery({ queryKey: ["automation-batches"], queryFn: personalApi.batches, enabled: open && !offline, retry: false });

  const refresh = async () => {
    await Promise.all([qc.invalidateQueries({ queryKey: ["automation-questions"] }), qc.invalidateQueries({ queryKey: ["automation-batches"] })]);
    onChanged?.();
  };

  const answer = async (id: string, option: string, revision: number) => {
    setBusyId(id); setError(""); setMessage("");
    try { await personalApi.answerAutomation(id, option, revision); await refresh(); setMessage("پاسخ ثبت شد."); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "پاسخ ثبت نشد. دوباره بارگذاری کنید."); }
    finally { setBusyId(null); }
  };

  const reject = async (id: string, revision: number) => {
    setBusyId(id); setError(""); setMessage("");
    try { await personalApi.rejectAutomation(id, revision); await refresh(); setMessage("این پیشنهاد رد شد."); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "پیشنهاد رد نشد."); }
    finally { setBusyId(null); }
  };

  const showDetails = async (id: string) => {
    setError("");
    try { setDetails(await personalApi.batch(id)); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "جزئیات بارگذاری نشد."); }
  };

  const undo = async (batch: AutomationBatchDetail) => {
    setBusyId(batch.id); setError(""); setMessage("");
    try { await personalApi.undoBatch(batch.id, batch.revision); setDetails(null); await refresh(); setMessage("تغییرها بازگردانده شدند."); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "بازگردانی انجام نشد؛ ممکن است موردی بعداً ویرایش شده باشد."); }
    finally { setBusyId(null); }
  };

  return (
    <section className="space-y-3" aria-labelledby="automation-title">
      <div className="flex items-center justify-between gap-3">
        <div><h3 id="automation-title" className="font-bold text-ink">تغییرهای هوشمند</h3><p className="mt-1 text-xs leading-5 text-ink-muted">پرسش‌های کوتاه و تغییرهای اخیر را مرور کن.</p></div>
        <button type="button" aria-expanded={open} onClick={() => setOpen((value) => !value)} className="min-h-11 min-w-11 rounded-xl border border-border text-ink" aria-label={open ? "بستن تغییرهای هوشمند" : "نمایش تغییرهای هوشمند"}>{open ? <ChevronUp className="mx-auto h-4 w-4" /> : <ChevronDown className="mx-auto h-4 w-4" />}</button>
      </div>
      {open && (offline ? <p role="status" className="rounded-xl border border-warning/40 bg-warning-soft p-3 text-sm text-ink">برای دریافت سؤال‌ها و سابقه، آنلاین شوید.</p> : <>
        {questions.isPending && <p role="status" className="text-sm text-ink-muted">در حال بررسی…</p>}
        {questions.isError && <button type="button" onClick={() => void questions.refetch()} className="min-h-11 rounded-xl border border-border px-3 text-sm text-ink">سؤال‌ها بارگذاری نشدند؛ تلاش دوباره</button>}
        {(questions.data?.results || []).map((question) => <article key={question.id} className="rounded-2xl border border-border bg-surface p-4 space-y-3">
          <div><h4 className="font-semibold leading-6 text-ink">{question.text}</h4><p className="mt-1 text-xs leading-5 text-ink-muted">{question.reason}</p></div>
          <div className="grid gap-2">
            {question.options.map((option) => <button type="button" key={option.key} disabled={busyId === question.id} onClick={() => void answer(question.id, option.key, question.revision)} className="min-h-11 rounded-xl border border-border bg-surface-subtle px-3 text-start text-sm text-ink hover:border-accent focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50">{option.label}</button>)}
          </div>
          <button type="button" disabled={busyId === question.id} onClick={() => void reject(question.id, question.revision)} className="min-h-11 text-xs font-semibold text-ink-muted hover:text-danger disabled:opacity-50"><X className="me-1 inline h-4 w-4" />رد کردن</button>
        </article>)}
        {!questions.isPending && !questions.isError && questions.data?.results.length === 0 && <p className="rounded-xl border border-border p-3 text-sm text-ink-muted">فعلاً پرسش بازی نیست.</p>}

        <div className="space-y-2 pt-2">
          <h4 className="text-sm font-bold text-ink">سابقهٔ اعمال‌شده</h4>
          {batches.isPending && <p role="status" className="text-xs text-ink-muted">در حال بارگذاری سابقه…</p>}
          {batches.isError && <button type="button" onClick={() => void batches.refetch()} className="min-h-11 text-xs text-ink-secondary">سابقه بارگذاری نشد؛ تلاش دوباره</button>}
          {(batches.data?.results || []).slice(0, 10).map((batch) => <div key={batch.id} className="rounded-xl border border-border px-3 py-3">
            <div className="flex items-start justify-between gap-3"><div className="min-w-0"><p className="text-sm font-medium leading-6 text-ink">{batch.summary}</p><p className="mt-1 text-xs text-ink-muted">{batch.applied_at ? formatInstant(batch.applied_at) : "هنوز اعمال نشده"}</p></div><button type="button" onClick={() => void showDetails(batch.id)} className="min-h-11 shrink-0 rounded-lg px-2 text-xs font-semibold text-accent">جزئیات</button></div>
          </div>)}
          {details && <div className="rounded-2xl border border-accent/30 bg-accent-soft/20 p-4 space-y-3" aria-label="جزئیات تغییر">
            <div className="flex items-center justify-between gap-2"><h5 className="font-bold text-ink">قبل و بعد</h5><button type="button" onClick={() => setDetails(null)} aria-label="بستن جزئیات" className="min-h-11 min-w-11 rounded-lg text-ink"><X className="mx-auto h-4 w-4" /></button></div>
            {details.operations.map((operation, index) => <div key={`${operation.label}-${index}`} className="border-t border-border/70 pt-2 text-sm leading-6"><p className="font-semibold text-ink">{operation.label}</p><p className="text-ink-secondary">پیش از تغییر: {displayValue(operation.before)}</p><p className="text-ink-secondary">اکنون: {displayValue(operation.after)}</p><p className="text-xs text-ink-muted">{operation.reason}</p></div>)}
            {details.can_undo && <button type="button" disabled={busyId === details.id} onClick={() => void undo(details)} className="min-h-11 w-full rounded-xl border border-border text-sm font-semibold text-ink disabled:opacity-50"><RotateCcw className="me-2 inline h-4 w-4" />بازگرداندن این تغییرها</button>}
          </div>}
        </div>
        {(message || error) && <p role={error ? "alert" : "status"} className={error ? "text-sm text-danger" : "text-sm text-success"}>{error || <><Check className="me-1 inline h-4 w-4" />{message}</>}</p>}
      </>)}
    </section>
  );
}

function displayValue(value: unknown): string {
  if (value == null || value === "") return "ثبت نشده";
  if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") return String(value);
  if (Array.isArray(value)) return value.map(displayValue).join("، ");
  if (typeof value === "object") return Object.values(value as Record<string, unknown>).map(displayValue).join(" · ");
  return "ثبت نشده";
}
