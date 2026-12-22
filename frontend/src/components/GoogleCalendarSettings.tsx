import { useState } from "react";
import { formatInstant } from "../timezone";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";

const CALENDAR_QUERY = ["google-calendar-connection"] as const;

const callbackCopy: Record<string, string> = {
  connected: "تقویم گوگل وصل شد. حالا تقویم‌های موردنظرتان را انتخاب کنید.",
  feature_disabled: "اتصال در این فضا دیگر فعال نیست. برای ادامه با مدیر فضا هماهنگ کنید.",
  cancelled: "اتصال تقویم لغو شد.",
  state_invalid: "درخواست اتصال معتبر نمانده است؛ دوباره شروع کنید.",
  insufficient_scope: "دسترسی لازم داده نشد؛ برای استفاده باید دسترسی خواندن زمان‌های آزاد تأیید شود.",
  provider_unavailable: "گوگل پاسخ نداد؛ بعداً دوباره تلاش کنید.",
  authorization_failed: "اتصال از طرف گوگل تکمیل نشد.",
};

export function GoogleCalendarSettings({
  enabled,
  mirroringEnabled,
  callbackStatus,
}: { enabled: boolean; mirroringEnabled?: boolean; callbackStatus?: string }) {
  const queryClient = useQueryClient();
  const [selectedIds, setSelectedIds] = useState<string[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [confirmDisconnect, setConfirmDisconnect] = useState(false);
  const query = useQuery({
    queryKey: CALENDAR_QUERY,
    queryFn: api.googleCalendarConnection,
    // Read status even after entitlement loss so the owner can still disconnect.
    enabled: true,
    retry: false,
  });

  const snapshot = query.data;
  const connection = snapshot?.connection;
  const calendars = connection?.calendars.filter((calendar) => calendar.active) ?? [];
  const currentSelection = selectedIds ?? calendars.filter((calendar) => calendar.selected).map((calendar) => calendar.id);
  const connected = connection?.status === "connected";
  const run = async (action: () => Promise<string | void>) => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const result = await action();
      if (typeof result === "string") setMessage(result);
      await queryClient.invalidateQueries({ queryKey: CALENDAR_QUERY });
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "عملیات انجام نشد؛ دوباره تلاش کنید.");
    } finally {
      setBusy(false);
    }
  };

  const startConnect = (includeMirroring = false) => run(async () => {
    const result = await api.startGoogleCalendarConnect(includeMirroring);
    window.location.assign(result.authorization_url);
  });
  const plannerCalendar = connection?.planner_calendar;

  const disconnectDialog = confirmDisconnect && (
    <div className="fixed inset-0 z-[60] flex items-end justify-center bg-black/70 p-4 pt-[max(1rem,env(safe-area-inset-top))]" role="presentation" onClick={() => setConfirmDisconnect(false)}>
      <div className="w-full max-w-[440px] space-y-3 rounded-2xl bg-surface p-5" role="alertdialog" aria-modal="true" aria-labelledby="calendar-disconnect-title" onClick={(event) => event.stopPropagation()}>
        <h5 id="calendar-disconnect-title" className="font-bold">قطع اتصال تقویم گوگل؟</h5>
        <p className="text-xs leading-6 text-ink-secondary">دسترسی گوگل لغو و داده‌های محلی پاک می‌شود. رویدادهای موجود، از جمله رویدادهای تقویم اختصاصی برنامه‌ریز، باقی می‌مانند و دیگر همگام نمی‌شوند.</p>
        <div className="grid grid-cols-2 gap-2">
          <button type="button" disabled={busy} onClick={() => setConfirmDisconnect(false)} className="rounded-xl bg-surface-subtle px-3 py-3 text-sm font-bold">انصراف</button>
          <button type="button" disabled={busy} onClick={() => void run(async () => {
            const result = await api.disconnectGoogleCalendar();
            setConfirmDisconnect(false);
            return result.message || "اتصال قطع شد و داده‌های تقویم پاک شدند.";
          })} className="rounded-xl bg-danger-soft px-3 py-3 text-sm font-bold text-danger">قطع اتصال</button>
        </div>
      </div>
    </div>
  );

  if (!enabled || snapshot?.enabled === false) {
    if (!connection) return null;
    return (
      <section className="rounded-2xl border border-border p-4 space-y-3" aria-labelledby="google-calendar-title">
        <h4 id="google-calendar-title" className="font-bold text-sm">تقویم گوگل</h4>
        <p className="text-xs leading-6 text-ink-secondary">استفادهٔ Pro از تقویم در این فضا متوقف است. اتصال و داده‌ها باقی می‌مانند؛ برای لغو دسترسی گوگل یا پاک‌کردن داده‌های محلی، می‌توانید اتصال را قطع کنید.</p>
        {message && <p className="text-xs text-success" role="status">{message}</p>}
        {error && <p className="text-xs text-danger" role="alert">{error}</p>}
        <button type="button" disabled={busy} onClick={() => setConfirmDisconnect(true)} className="min-h-11 w-full rounded-xl border border-danger/70 px-4 py-2.5 text-xs font-bold text-danger disabled:opacity-50">قطع اتصال و پاک‌کردن داده‌های تقویم</button>
        {disconnectDialog}
      </section>
    );
  }

  return (
    <section className="rounded-2xl border border-border p-4 space-y-3" aria-labelledby="google-calendar-title">
      <div className="space-y-1">
        <h4 id="google-calendar-title" className="font-bold text-sm">تقویم گوگل</h4>
        <p className="text-xs text-ink-muted leading-6">
          فقط زمان‌های آزاد برای برنامه‌ریزی خوانده می‌شود؛ عنوان، توضیح و مهمان‌های رویدادها در برنامه ذخیره نمی‌شوند.
        </p>
      </div>

      {(callbackStatus && callbackCopy[callbackStatus]) && (
        <p className="text-xs text-success" role="status">{callbackCopy[callbackStatus]}</p>
      )}
      {message && <p className="text-xs text-success" role="status">{message}</p>}
      {error && <p className="text-xs text-danger" role="alert">{error}</p>}
      {query.isError && <p className="text-xs text-danger" role="alert">وضعیت اتصال بارگذاری نشد.</p>}

      {query.isLoading ? (
        <p className="text-xs text-ink-muted" role="status">در حال بررسی اتصال…</p>
      ) : !snapshot?.configured ? (
        <p className="text-xs text-ink-muted">اتصال تقویم در این نسخه پیکربندی نشده است.</p>
      ) : !connected ? (
        <div className="space-y-2">
          {connection?.status === "needs_reauth" && <p className="text-xs text-warning">برای ادامه، دوباره به گوگل وصل شوید.</p>}
          <button type="button" disabled={busy} onClick={() => void startConnect()} className="w-full rounded-xl bg-accent px-4 py-3 text-sm font-bold text-accent-ink disabled:opacity-50">
            {busy ? "در حال اتصال…" : connection ? "اتصال دوباره به گوگل" : "اتصال تقویم گوگل"}
          </button>
        </div>
      ) : (
        <div className="space-y-3">
          <p className="text-xs text-success">حساب گوگل متصل است.</p>
          {calendars.length === 0 ? (
            <p className="text-xs text-ink-muted">هنوز تقویمی دریافت نشده است. فهرست را به‌روز کنید.</p>
          ) : (
            <fieldset className="space-y-2">
              <legend className="text-xs font-bold text-ink-secondary">تقویم‌هایی که زمان آزادشان بررسی شود</legend>
              {calendars.map((calendar) => (
                <label key={calendar.id} className="flex min-h-11 items-center gap-3 rounded-xl bg-canvas px-3 py-2 text-sm">
                  <input
                    type="checkbox"
                    checked={currentSelection.includes(calendar.id)}
                    disabled={busy}
                    onChange={(event) => setSelectedIds((ids) => {
                      const before = ids ?? calendars.filter((row) => row.selected).map((row) => row.id);
                      return event.target.checked ? [...before, calendar.id] : before.filter((id) => id !== calendar.id);
                    })}
                    className="h-5 w-5 accent-accent"
                  />
                  <span className="min-w-0 flex-1 truncate">{calendar.summary}</span>
                  <span className="shrink-0 text-[10px] text-ink-muted">
                    {calendar.sync_status === "ready" ? "به‌روز" : calendar.sync_status === "syncing" ? "در حال همگام‌سازی" : calendar.sync_status === "error" ? "نیازمند بررسی" : "در صف"}
                  </span>
                </label>
              ))}
              <button type="button" disabled={busy || currentSelection.length === calendars.filter((row) => row.selected).length && calendars.every((row) => currentSelection.includes(row.id) === row.selected)}
                onClick={() => void run(async () => {
                  const result = await api.selectGoogleCalendars(currentSelection);
                  setSelectedIds(null);
                  return result.message;
                })}
                className="w-full rounded-xl border border-border-strong px-4 py-2.5 text-sm font-bold disabled:opacity-50">
                ذخیرهٔ انتخاب‌ها
              </button>
            </fieldset>
          )}
          <div className="grid grid-cols-2 gap-2">
            <button type="button" disabled={busy} onClick={() => void run(async () => (await api.refreshGoogleCalendars()).message)} className="rounded-xl bg-surface-subtle px-3 py-3 text-xs font-bold disabled:opacity-50">به‌روزرسانی فهرست</button>
            <button type="button" disabled={busy || currentSelection.length === 0} onClick={() => void run(async () => (await api.syncGoogleCalendars()).message)} className="rounded-xl bg-surface-subtle px-3 py-3 text-xs font-bold disabled:opacity-50">همگام‌سازی زمان‌ها</button>
          </div>
          {connection.last_successful_sync_at && (
            <p className="text-[11px] text-ink-muted">آخرین همگام‌سازی موفق: <time dateTime={connection.last_successful_sync_at}>{formatInstant(connection.last_successful_sync_at)}</time></p>
          )}
          {mirroringEnabled && (
            <section className="space-y-2 rounded-xl border border-border-strong p-3" aria-labelledby="calendar-mirroring-title">
              <h5 id="calendar-mirroring-title" className="text-xs font-bold">ثبت برنامه‌ها در تقویم اختصاصی برنامه‌ریز</h5>
              <p className="text-xs leading-6 text-ink-muted">
                فقط FocusBlockها در یک تقویم ثانویهٔ متعلق به خودتان نوشته می‌شوند. تقویم‌های دیگر تغییر نمی‌کنند؛ حذف رویداد در گوگل فقط زمان‌بندی را در برنامه‌ریز باز می‌کند و کار و سابقه را پاک نمی‌کند.
              </p>
              {!connection.mirror_scope_granted ? (
                <button type="button" disabled={busy} onClick={() => void startConnect(true)} className="w-full rounded-xl border border-border-strong px-3 py-3 text-xs font-bold disabled:opacity-50">
                  {busy ? "در حال رفتن به گوگل…" : "اجازهٔ جداگانهٔ تقویم اختصاصی"}
                </button>
              ) : plannerCalendar?.status === "ready" && plannerCalendar.mirror_enabled ? (
                <div className="space-y-2">
                  <p className="text-xs text-success" role="status">تقویم اختصاصی آماده است؛ برنامه‌های باز همگام می‌شوند.</p>
                  {plannerCalendar.last_reconciled_at && <p className="text-[11px] text-ink-muted">آخرین بررسی تغییرها: {formatInstant(plannerCalendar.last_reconciled_at)}</p>}
                  {plannerCalendar.open_cases.length > 0 && (
                    <div className="space-y-2" aria-label="تغییرهای نیازمند تصمیم شما">
                      {plannerCalendar.open_cases.map((item) => (
                        <div key={item.id} className="rounded-lg bg-canvas p-3 text-xs leading-6" data-testid="calendar-reconciliation-case">
                          <p className="font-bold">{item.kind === "ambiguous_link" ? "یک رویداد به‌طور قطعی به برنامه‌ای وصل نیست." : `زمان «${item.task_title || "برنامه"}» هم‌زمان در دو جا تغییر کرده است.`}</p>
                          <p className="text-ink-muted">زمان برنامه‌ریز و تقویم گوگل را مرور کنید و انتخاب کنید.</p>
                          <div className="mt-2 grid grid-cols-2 gap-2">
                            {item.kind === "ambiguous_link" ? (
                              <>
                                <button type="button" disabled={busy} onClick={() => void run(async () => {
                                  await api.resolveGoogleCalendarCase(item.id, "link");
                                  return "رویداد به برنامه وصل شد.";
                                })} className="min-h-11 rounded-lg bg-surface-subtle px-2 py-2 font-bold disabled:opacity-50">وصل‌کردن رویداد</button>
                                <button type="button" disabled={busy} onClick={() => void run(async () => {
                                  await api.resolveGoogleCalendarCase(item.id, "ignore");
                                  return "رویداد نادیده گرفته شد.";
                                })} className="min-h-11 rounded-lg border border-border-strong px-2 py-2 font-bold disabled:opacity-50">نادیده‌گرفتن</button>
                              </>
                            ) : (
                              <>
                                <button type="button" disabled={busy} onClick={() => void run(async () => {
                                  await api.resolveGoogleCalendarCase(item.id, "keep_local");
                                  return "زمان برنامه‌ریز انتخاب شد؛ همگام‌سازی آن در صف است.";
                                })} className="min-h-11 rounded-lg bg-surface-subtle px-2 py-2 font-bold disabled:opacity-50">نگه‌داشتن زمان برنامه‌ریز</button>
                                <button type="button" disabled={busy} onClick={() => void run(async () => {
                                  await api.resolveGoogleCalendarCase(item.id, "accept_external");
                                  return "زمان تقویم گوگل پذیرفته شد.";
                                })} className="min-h-11 rounded-lg border border-border-strong px-2 py-2 font-bold disabled:opacity-50">پذیرفتن زمان گوگل</button>
                              </>
                            )}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              ) : (
                <div className="space-y-2">
                  {plannerCalendar?.status === "creation_unknown" && <p className="text-xs text-warning">پاسخ ساخت تقویم کامل نرسید؛ پیش از تلاش دوباره، تقویم با شناسهٔ امن بررسی می‌شود.</p>}
                  {plannerCalendar?.status === "creating" && <p className="text-xs text-ink-muted" role="status">تقویم اختصاصی در صف آماده‌سازی است.</p>}
                  <button type="button" disabled={busy || plannerCalendar?.status === "creating"} onClick={() => void run(async () => (await api.enableGoogleCalendarMirroring()).message)} className="w-full rounded-xl bg-surface-subtle px-3 py-3 text-xs font-bold disabled:opacity-50">
                    {busy ? "در حال آماده‌سازی…" : plannerCalendar?.status === "creation_unknown" ? "بررسی وضعیت ساخت" : "ساخت تقویم اختصاصی و روشن‌کردن همگام‌سازی"}
                  </button>
                </div>
              )}
            </section>
          )}
          <button type="button" disabled={busy} onClick={() => setConfirmDisconnect(true)} className="w-full rounded-xl border border-danger/70 px-4 py-2.5 text-xs font-bold text-danger disabled:opacity-50">قطع اتصال و پاک‌کردن داده‌های تقویم</button>
        </div>
      )}

      {disconnectDialog}
    </section>
  );
}
