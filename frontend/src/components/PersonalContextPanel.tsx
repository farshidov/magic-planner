import { useEffect, useMemo, useState } from "react";
import { ArrowRight, Clock3, Pencil, RefreshCw, Sparkles } from "lucide-react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { personalApi, type InterviewSession, type PersonalContext, type PersonalContextSnapshot } from "../personal";
import { Sheet } from "./Sheet";
import { AutomationInbox } from "./AutomationInbox";

const kindLabel: Record<PersonalContext["kind"], string> = { role: "مسئولیت", area: "حوزه", project: "پروژه" };

export function PersonalContextPanel({ open, onClose, onStartInterview, offline = false }: {
  open: boolean;
  onClose: () => void;
  onStartInterview: (trigger?: InterviewSession["trigger"]) => void;
  offline?: boolean;
}) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState<Partial<PersonalContext>>({});
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const profile = useQuery({
    queryKey: ["personal-context"], queryFn: personalApi.profile,
    enabled: open && !offline, retry: false, staleTime: 20_000,
  });
  const snapshot = profile.data;
  const contexts = useMemo(() => (snapshot?.contexts || []).filter((item) => item.status === "active"), [snapshot?.contexts]);

  useEffect(() => {
    setEditing(null);
    setMessage("");
    setError("");
  }, [open]);

  const beginEdit = (context: PersonalContext) => {
    setEditing(context.id);
    setDraft({
      label: context.label,
      definition: context.definition,
      aliases: context.aliases,
      planning_mode: context.planning_mode,
      scope_mode: context.scope_mode,
      weekly_capacity_minutes: context.weekly_capacity_minutes,
    });
    setMessage("");
    setError("");
  };

  const save = async (context: PersonalContext) => {
    setSaving(true);
    setError("");
    try {
      if (!snapshot) throw new Error("پروفایل بارگذاری نشده است.");
      await personalApi.patchContext(snapshot.revision, context.id, context.revision, draft);
      await qc.invalidateQueries({ queryKey: ["personal-context"] });
      setEditing(null);
      setMessage("تغییر ذخیره شد.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "تغییر ذخیره نشد. دوباره بارگذاری کنید.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Sheet open={open} onClose={onClose} title="دستیار من چه می‌داند" subtitle="نقش‌ها، حوزه‌ها و پروژه‌هایی که دستیار به یاد دارد" testId="personal-context-sheet">
      {offline ? (
        <p role="status" className="rounded-xl border border-warning/40 bg-warning-soft p-3 text-sm leading-6 text-ink">برای دیدن و اصلاح این‌ها آنلاین شوید.</p>
      ) : profile.isPending ? (
        <p role="status" className="py-8 text-center text-sm text-ink-muted">در حال بارگذاری…</p>
      ) : profile.isError ? (
        <div className="space-y-3 rounded-2xl border border-border bg-surface-subtle p-4 text-sm leading-6">
          <p className="text-ink">الان در دسترس نیست.</p>
          <button type="button" onClick={() => void profile.refetch()} className="min-h-11 rounded-xl border border-border px-3 text-ink"><RefreshCw className="me-2 inline h-4 w-4" />تلاش دوباره</button>
        </div>
      ) : (
        <>
          <div className="rounded-2xl border border-accent/30 bg-accent-soft/30 p-4 space-y-3">
            <div className="flex items-start gap-3">
              <Sparkles className="mt-0.5 h-5 w-5 shrink-0 text-accent" aria-hidden="true" />
              <div className="min-w-0 flex-1">
                <h3 className="font-bold text-ink">{snapshot?.interview_done ? "چیزی عوض شده؟" : "هنوز با هم آشنا نشده‌ایم"}</h3>
                <p className="mt-1 text-sm leading-6 text-ink-secondary">{snapshot?.interview_done ? "به دستیار بگویید؛ فقط چیزهایی را می‌پرسد که هنوز نمی‌داند." : "ده دقیقه گفتگو، فقط یک بار. هر چیزی را که دستیار بفهمد، قبل از ذخیره نشانتان می‌دهد."}</p>
              </div>
            </div>
            <button type="button" disabled={!snapshot?.features.interview} onClick={() => onStartInterview(snapshot?.exception_interview_due ? "exception" : snapshot?.interview_due ? "monthly" : "user_requested")} className="min-h-11 w-full rounded-xl bg-accent px-4 text-sm font-bold text-accent-ink disabled:opacity-50">
              {snapshot?.interview_done ? "گفتگو با دستیار" : "شروع آشنایی"}
            </button>
            {!snapshot?.features.interview && <p className="text-xs text-ink-muted">دستیار هنوز برای این حساب روشن نشده است.</p>}
          </div>

          {snapshot?.interview_due && <div className="flex items-start gap-2 rounded-xl border border-warning/40 bg-warning-soft p-3 text-sm leading-6 text-ink"><Clock3 className="mt-1 h-4 w-4 shrink-0 text-warning" />مدتی گذشته؛ شاید چیزی عوض شده باشد. کافی است به دستیار بگویید.</div>}
          {snapshot?.exception_interview_due && <div className="flex items-start gap-2 rounded-xl border border-warning/40 bg-warning-soft p-3 text-sm leading-6 text-ink"><Clock3 className="mt-1 h-4 w-4 shrink-0 text-warning" />دو کار مشابه با شناخت فعلی جور نشدند؛ یک مصاحبهٔ کوتاه می‌تواند مرز آن‌ها را روشن کند.</div>}

          <section className="space-y-3" aria-labelledby="context-list-title">
            <div className="flex items-center justify-between gap-3">
              <h3 id="context-list-title" className="font-bold text-ink">نقش‌ها و حوزه‌ها</h3>
              <span className="text-xs text-ink-muted">{new Intl.NumberFormat("fa-IR").format(contexts.length)} مورد</span>
            </div>
            {contexts.length === 0 ? (
              <p className="rounded-xl border border-border p-4 text-sm leading-6 text-ink-muted">هنوز چیزی نیست. بعد از آشنایی با دستیار، هر چه تأیید کنید اینجا می‌آید.</p>
            ) : contexts.map((context) => (
              <article key={context.id} className="rounded-2xl border border-border bg-surface p-4 space-y-3">
                {editing === context.id ? (
                  <form aria-label={`ویرایش ${context.label}`} onSubmit={(event) => { event.preventDefault(); void save(context); }} className="space-y-3">
                    <label className="block space-y-1.5 text-sm text-ink">
                      <span>نام</span>
                      <input name="label" value={String(draft.label ?? "")} maxLength={120} onChange={(event) => setDraft((value) => ({ ...value, label: event.target.value }))} className="w-full rounded-xl border border-border bg-surface-subtle p-3 text-base text-ink focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent" />
                    </label>
                    <label className="block space-y-1.5 text-sm text-ink">
                      <span>چه چیزهایی را پوشش می‌دهد؟</span>
                      <textarea name="definition" value={String(draft.definition ?? "")} maxLength={1000} rows={3} onChange={(event) => setDraft((value) => ({ ...value, definition: event.target.value }))} className="w-full resize-y rounded-xl border border-border bg-surface-subtle p-3 text-base leading-6 text-ink focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent" />
                    </label>
                    {context.kind === "project" && <label className="block space-y-1.5 text-sm text-ink"><span>روش برنامه‌ریزی</span><select name="planning_mode" value={String(draft.planning_mode)} onChange={(event) => setDraft((value) => ({ ...value, planning_mode: event.target.value as PersonalContext["planning_mode"] }))} className="w-full rounded-xl border border-border bg-surface-subtle p-3 text-base text-ink"><option value="daily">کارهای روزانه</option><option value="goal_driven">هدف‌محور</option><option value="mixed">ترکیبی</option></select></label>}
                    <label className="block space-y-1.5 text-sm text-ink"><span>دامنهٔ برنامه‌ریزی</span><select name="scope_mode" value={String(draft.scope_mode)} onChange={(event) => setDraft((value) => ({ ...value, scope_mode: event.target.value as PersonalContext["scope_mode"] }))} className="w-full rounded-xl border border-border bg-surface-subtle p-3 text-base text-ink"><option value="managed">کارها را مدیریت کن</option><option value="busy_only">فقط زمان‌های اشغال را نگه دار</option></select></label>
                    <div className="flex gap-2"><button type="submit" disabled={saving} className="min-h-11 flex-1 rounded-xl bg-accent px-3 text-sm font-bold text-accent-ink disabled:opacity-50">ذخیره تغییر</button><button type="button" onClick={() => setEditing(null)} className="min-h-11 rounded-xl border border-border px-3 text-sm text-ink">لغو</button></div>
                  </form>
                ) : (
                  <>
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0"><p className="text-xs text-ink-muted">{kindLabel[context.kind]}</p><h4 className="mt-1 font-bold text-ink">{context.label}</h4><p className="mt-2 text-sm leading-6 text-ink-secondary">{context.definition || "هنوز توضیحی ثبت نشده."}</p></div>
                      <button type="button" aria-label={`ویرایش ${context.label}`} onClick={() => beginEdit(context)} className="min-h-11 min-w-11 shrink-0 rounded-xl border border-border text-ink"><Pencil className="mx-auto h-4 w-4" /></button>
                    </div>
                    {context.scope_mode === "busy_only" && <p className="rounded-lg bg-surface-subtle px-3 py-2 text-xs leading-5 text-ink-muted">جزئیات کار نگهداری نمی‌شود؛ فقط زمان‌های اشغال برای برنامه‌ریزی لحاظ می‌شوند.</p>}
                    {context.included_examples.length > 0 && <p className="text-xs leading-5 text-ink-muted">نمونه‌ها: {context.included_examples.join("، ")}</p>}
                  </>
                )}
              </article>
            ))}
          </section>

          {snapshot?.features.autofill && <AutomationInbox offline={offline} onChanged={() => { void qc.invalidateQueries({ queryKey: ["personal-context"] }); }} />}
          {(message || error) && <p role={error ? "alert" : "status"} className={error ? "text-sm text-danger" : "text-sm text-success"}>{error || message}</p>}
          <button type="button" onClick={onClose} className="min-h-11 w-full rounded-xl border border-border text-sm font-semibold text-ink"><ArrowRight className="me-2 inline h-4 w-4" />بازگشت</button>
        </>
      )}
    </Sheet>
  );
}

export function emptyPersonalContextSnapshot(): PersonalContextSnapshot {
  return { revision: 0, policy_version: null, last_reviewed_at: null, contexts: [], patterns: [], facts: [], interview_due: false, exception_interview_due: false, features: { interview: false, autofill: false } };
}
