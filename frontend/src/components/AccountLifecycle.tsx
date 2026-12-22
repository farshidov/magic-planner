import { useEffect, useState } from "react";
import { formatInstant } from "../timezone";
import { api, type AccountDeletionSnapshot } from "../api";

function faDate(value: string) {
  return formatInstant(value);
}

function blockerText(code: string) {
  const messages: Record<string, string> = {
    calendar_connection_active: "ابتدا اتصال Google Calendar را از تنظیمات قطع کنید.",
    billing_retention_review: "سوابق پرداخت باید جداگانه بررسی شوند؛ پاک‌سازی خودکار تا آن زمان متوقف می‌ماند.",
    proposal_worker_active: "یک کار پس‌زمینه هنوز در حال اجراست؛ پاک‌سازی دوباره بررسی می‌شود.",
    calendar_worker_active: "همگام‌سازی تقویم هنوز در حال پایان است؛ پاک‌سازی دوباره بررسی می‌شود.",
    semantic_worker_active: "یک بررسی هوشمند هنوز در حال اجراست؛ پاک‌سازی دوباره بررسی می‌شود.",
    push_worker_active: "ارسال یادآوری هنوز در حال پایان است؛ پاک‌سازی دوباره بررسی می‌شود.",
    protected_domain_reference: "یک پیوند تاریخی نیاز به بررسی پشتیبانی دارد؛ داده‌ها حفظ شده‌اند.",
    database_reference_conflict: "یک پیوند داده نیاز به بررسی پشتیبانی دارد؛ داده‌ها حفظ شده‌اند.",
  };
  return messages[code] || "پاک‌سازی برای بررسی ایمنی متوقف شده است؛ داده‌ها حذف نشده‌اند.";
}

export function AccountLifecycle() {
  const [snapshot, setSnapshot] = useState<AccountDeletionSnapshot | null>(null);
  const [password, setPassword] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  const reload = async () => setSnapshot(await api.accountDeletion());
  useEffect(() => { void reload().catch(() => setError("وضعیت چرخهٔ حساب بارگذاری نشد.")); }, []);

  const download = async () => {
    setBusy(true);
    setError("");
    try {
      const payload = await api.accountExport();
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "planner-account-export.json";
      document.body.append(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
      setMessage("نسخهٔ داده‌های حساب آماده شد.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "خروجی حساب آماده نشد.");
    } finally {
      setBusy(false);
    }
  };

  const submitDeletion = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      await api.requestAccountDeletion(password, confirmation);
      setPassword("");
      setConfirmation("");
      setMessage("درخواست حذف با مهلت بازگشت ثبت شد.");
      await reload();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "درخواست حذف ثبت نشد.");
    } finally {
      setBusy(false);
    }
  };

  const cancel = async () => {
    setBusy(true);
    setError("");
    try {
      await api.cancelAccountDeletion();
      setMessage("درخواست حذف لغو شد و داده‌ها باقی می‌مانند.");
      await reload();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "درخواست حذف لغو نشد.");
    } finally {
      setBusy(false);
    }
  };

  const deletion = snapshot?.request;
  const scheduled = deletion && ["scheduled", "blocked", "processing"].includes(deletion.status);

  return (
    <section className="space-y-3 rounded-2xl border border-border bg-surface p-4" aria-label="داده‌های حساب">
      <div>
        <p className="text-xs leading-5 text-ink-muted">خروجی شامل محتوای فضای کاری و سابقهٔ برنامه‌ریزی است. رمزها، نشست‌ها، کلیدهای اتصال و دادهٔ خصوصی سرویس‌های دیگر در خروجی نیستند.</p>
      </div>
      <button type="button" disabled={busy} onClick={() => void download()} className="min-h-11 w-full rounded-xl border border-border-strong px-3 text-sm font-bold text-ink disabled:opacity-50">
        دریافت نسخهٔ داده‌های حساب
      </button>
      {message && <p role="status" className="text-xs text-success">{message}</p>}
      {error && <p role="alert" className="text-xs text-danger">{error}</p>}

      {(snapshot?.enabled || deletion) && <div className="border-t border-border pt-3 space-y-2">
        <h5 className="text-sm font-bold text-danger">حذف حساب</h5>
        <p className="text-xs leading-5 text-ink-muted">برای حذف، رمز فعلی و تأیید دوباره لازم است. مهلت بازگشت {snapshot?.grace_days ?? 7} روز است. رویدادها و تقویم‌هایی که در Google ساخته شده‌اند همان‌جا می‌مانند؛ Planner آن‌ها را پاک نمی‌کند.</p>
        {deletion && scheduled ? (
          <div className="space-y-2 rounded-xl border border-warning/60 bg-surface-subtle p-3">
            <p className="text-xs leading-5 text-warning">
              {deletion.status === "processing"
                ? "پاک‌سازی امن شروع شده است؛ نشست‌ها بسته شده‌اند."
                : `حذف برای ${faDate(deletion.scheduled_for)} برنامه‌ریزی شده است.`}
            </p>
            {deletion.blocker_code && <p className="text-xs leading-5 text-warning">{blockerText(deletion.blocker_code)}</p>}
            {deletion.can_cancel && <button type="button" disabled={busy} onClick={() => void cancel()} className="min-h-11 w-full rounded-xl border border-border-strong px-3 text-sm font-bold disabled:opacity-50">لغو درخواست حذف</button>}
          </div>
        ) : deletion?.status === "cancelled" ? (
          <p className="text-xs text-ink-muted">آخرین درخواست حذف لغو شده است.</p>
        ) : null}
        {snapshot?.enabled && !scheduled && (
          <form onSubmit={(event) => void submitDeletion(event)} className="space-y-2">
            {!snapshot.has_password ? (
              <p className="text-xs leading-5 text-warning">برای احراز دوباره، ابتدا از بخش تغییر رمز یک رمز برای حساب بگذارید.</p>
            ) : (
              <>
                <input type="password" required autoComplete="current-password" aria-label="رمز فعلی برای حذف حساب" placeholder="رمز فعلی" value={password} onChange={(event) => setPassword(event.target.value)} className="w-full rounded-xl border border-border bg-canvas p-3 text-base" />
                <input required autoComplete="off" aria-label="تأیید حذف حساب" placeholder="برای تأیید بنویسید: حذف حساب" value={confirmation} onChange={(event) => setConfirmation(event.target.value)} className="w-full rounded-xl border border-border bg-canvas p-3 text-base" />
                <button type="submit" disabled={busy || confirmation !== "حذف حساب" || !password} className="min-h-11 w-full rounded-xl border border-danger/70 px-3 text-sm font-bold text-danger disabled:opacity-40">ثبت درخواست حذف حساب</button>
              </>
            )}
          </form>
        )}
      </div>}
    </section>
  );
}
