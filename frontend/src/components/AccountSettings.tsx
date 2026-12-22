import { useEffect, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { ArrowRight, X } from "lucide-react";
import { api, getSessionId, setSession, type AuthSessionRow, type BillingOverview, type MeUser, type NotificationState, type PushSubscriptionStatus } from "../api";
import { APP_VERSION } from "../version";
import { faDigits } from "../jalali";
import { cn } from "../lib/utils";
import { GoogleCalendarSettings } from "./GoogleCalendarSettings";
import { AccountLifecycle } from "./AccountLifecycle";
import { TimeSheet } from "./TimePickerSheet";
import { AssistantSettings, TrashCard, UsageCard } from "./SettingsAssistant";
import { TimeZonePicker } from "./TimeZonePicker";
import { Group, Row, Segmented, Switch, TimeChip } from "./settings/ui";
import { DEFAULT_TIME_ZONE, formatInstant, zoneClock, zoneLabel } from "../timezone";

interface Props {
  onCoach?: () => void;
  onInterview?: () => void;
  onTrashRestored?: () => void;
  onPersonalContext?: () => void;
  onHelp?: () => void;
  me: MeUser | null;
  quiet: { start: string; end: string };
  onQuiet: (q: { start: string; end: string }) => void;
  morning: { start: string; end: string };
  onMorning: (q: { start: string; end: string }) => void;
  onClose: () => void;
  onMe: (me: MeUser) => void;
  onOpenAdmin: () => void;
  onLogout: () => void;
  onBeforeLogout?: () => Promise<void>;
  onRequestLogout: () => void;
  onAskNotifications?: () => void;
  onDisableScheduledPush?: () => void;
  scheduledPushAvailable?: boolean;
  scheduledPushSubscribed?: boolean;
  pushStatus?: PushSubscriptionStatus | null;
  notificationState?: NotificationState;
  lastTestResult?: import("../api").PushTestResult | null;
  notifStatus?: string;
  calendarSyncEnabled?: boolean;
  calendarMirroringEnabled?: boolean;
}

type Tab = "account" | "customize" | "assistant";
type Section = "main" | "password" | "email" | "sessions" | "trash" | "data" | "memories" | "timezone";
type TimeTarget = "morning" | "night" | "quietStart" | "quietEnd";

const SECTION_TITLE: Record<Exclude<Section, "main">, string> = {
  password: "رمز عبور",
  email: "ایمیل",
  sessions: "دستگاه‌های واردشده",
  trash: "سطل زباله",
  data: "داده‌های حساب",
  memories: "یادداشت‌های دستیار",
  timezone: "منطقهٔ زمانی",
};

/** Same list as push_notifications.actions.SNOOZE_MINUTES on the server. */
const SNOOZE_CHOICES = [
  { value: 15, label: "۱۵ دقیقه" },
  { value: 30, label: "۳۰ دقیقه" },
  { value: 60, label: "۱ ساعت" },
  { value: 120, label: "۲ ساعت" },
];

const toMinutes = (value: string) => {
  const [h, m] = value.split(":").map(Number);
  return h * 60 + (m || 0);
};
const hm = (minutes: number) => `${String(Math.floor(minutes / 60)).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;

/** The morning window is no longer its own setting: it starts at the morning summary and lasts 90 minutes. */
export function morningWindowFor(digest: string): { start: string; end: string } {
  return { start: digest, end: hm(Math.min(toMinutes(digest) + 90, 23 * 60 + 59)) };
}

const field = "w-full rounded-xl border border-border bg-surface-subtle p-3 text-base text-ink outline-none focus:ring-2 focus:ring-accent/40";
const primary = "w-full min-h-[48px] rounded-xl bg-accent text-sm font-semibold text-accent-ink hover:bg-accent-hover disabled:opacity-50";

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="block space-y-1.5">
      <span className="text-xs font-medium text-ink-muted">{label}</span>
      {children}
    </label>
  );
}

export function AccountSettings({
  onCoach: _onCoach,
  onInterview,
  onTrashRestored,
  onPersonalContext,
  onHelp,
  me,
  quiet,
  onQuiet,
  morning: _morning,
  onMorning,
  onClose,
  onMe,
  onOpenAdmin,
  onLogout,
  onBeforeLogout,
  onRequestLogout,
  onAskNotifications,
  onDisableScheduledPush,
  scheduledPushAvailable,
  scheduledPushSubscribed,
  pushStatus,
  notificationState,
  lastTestResult,
  notifStatus,
  calendarSyncEnabled = false,
  calendarMirroringEnabled = false,
}: Props) {
  const [tab, setTab] = useState<Tab>("account");
  const [section, setSection] = useState<Section>("main");
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [current, setCurrent] = useState("");
  const [pw1, setPw1] = useState("");
  const [pw2, setPw2] = useState("");
  const [newEmail, setNewEmail] = useState("");
  const [emailPw, setEmailPw] = useState("");
  const [emailCode, setEmailCode] = useState("");
  const [emailHint, setEmailHint] = useState("");
  const [sessions, setSessions] = useState<AuthSessionRow[]>([]);
  const [memories, setMemories] = useState<{ id: string; content: string }[]>([]);
  const [memDraft, setMemDraft] = useState("");
  const [timeTarget, setTimeTarget] = useState<TimeTarget | null>(null);
  const [calendarCallbackStatus, setCalendarCallbackStatus] = useState("");
  const [billing, setBilling] = useState<BillingOverview | null>(null);
  const [billingBusy, setBillingBusy] = useState(false);
  const [billingError, setBillingError] = useState("");
  const trashQ = useQuery({ queryKey: ["trash"], queryFn: api.trash, retry: false, enabled: tab === "account" });

  useEffect(() => {
    if (!msg) return;
    const timer = window.setTimeout(() => setMsg(""), 3000);
    return () => window.clearTimeout(timer);
  }, [msg]);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const status = params.get("calendar");
    if (!status) return;
    setCalendarCallbackStatus(status);
    setTab("account");
    setSection("main");
    window.history.replaceState({}, "", window.location.pathname);
  }, []);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get("auth") === "change-email" && me) {
      setTab("account");
      setSection("email");
      setNewEmail(params.get("identifier") || me.pending_email || "");
      const token = params.get("token") || "";
      if (token && (params.get("identifier") || me.pending_email)) {
        setBusy(true);
        api
          .confirmEmail(params.get("identifier") || me.pending_email, undefined, token)
          .then((next) => {
            onMe(next);
            setMsg("ایمیل جدید تأیید شد.");
            window.history.replaceState({}, "", window.location.pathname);
          })
          .catch((e) => setErr(e instanceof Error ? e.message : "خطا"))
          .finally(() => setBusy(false));
      }
    }
  }, [me, onMe]);

  const loadSessions = async () => setSessions((await api.sessions()).sessions);
  useEffect(() => {
    if (section === "sessions") loadSessions().catch(() => setErr("فهرست دستگاه‌ها نیامد."));
  }, [section]);

  useEffect(() => {
    if (tab !== "assistant") return;
    api.memories().then((r) => setMemories(r.memories)).catch(() => undefined);
  }, [tab]);

  const showAccountMain = tab === "account" && section === "main";
  useEffect(() => {
    if (!showAccountMain || !me) return;
    setBillingBusy(true);
    api.billingOverview().then(setBilling).catch(() => setBillingError("وضعیت طرح نیامد.")).finally(() => setBillingBusy(false));
  }, [showAccountMain, me?.id]);

  const mine = getSessionId();
  const staff = Boolean(me?.is_staff);
  const plan = me?.plan;
  const aiUsed = me?.usage_month?.ai ?? 0;
  const aiLimit = plan?.monthly_ai_limit;
  const effectivePermission = notificationState?.permission ?? notifStatus;
  const effectiveDeviceSubscribed = notificationState?.device_subscribed ?? Boolean(scheduledPushSubscribed);
  const effectiveServerReady = notificationState?.server_ready ?? Boolean(pushStatus?.server_ready);
  const pushReady = effectivePermission === "granted" && effectiveDeviceSubscribed && effectiveServerReady;
  const timezoneValue = me?.timezone || DEFAULT_TIME_ZONE;
  const morningOn = Boolean(me?.morning_digest_enabled);
  const nightOn = Boolean(me?.night_summary_enabled);
  const morningTime = me?.morning_digest_time || "08:00";
  const nightTime = me?.night_summary_time || "21:00";

  /** Every setting saves the moment it changes; there are no save buttons. */
  const save = async (body: Record<string, string | boolean | number>, ok: string) => {
    setErr("");
    try {
      onMe(await api.patchMe(body));
      setMsg(ok);
      return true;
    } catch (reason) {
      setErr(reason instanceof Error ? reason.message : "ذخیره نشد.");
      return false;
    }
  };

  const pickTime = async (target: TimeTarget, value: string | null) => {
    if (!value) return;
    if (target === "morning") {
      const window = morningWindowFor(value);
      if (await save({ morning_digest_time: value, morning_start: window.start, morning_end: window.end }, "ساعت مرور صبح ذخیره شد.")) onMorning(window);
    } else if (target === "night") {
      await save({ night_summary_time: value }, "ساعت جمع‌بندی شب ذخیره شد.");
    } else {
      const next = { ...quiet, [target === "quietStart" ? "start" : "end"]: value };
      if (await save({ quiet_start: next.start, quiet_end: next.end }, "ساعات سکوت ذخیره شد.")) onQuiet(next);
    }
  };

  const billingAction = async (action: () => Promise<void>, fallback: string) => {
    setBillingBusy(true);
    setBillingError("");
    try {
      await action();
    } catch (reason) {
      setBillingError(reason instanceof Error ? reason.message : fallback);
    } finally {
      setBillingBusy(false);
    }
  };
  const startTrial = () => billingAction(async () => {
    await api.startProTrial();
    const [nextMe, nextBilling] = await Promise.all([api.me(), api.billingOverview()]);
    onMe(nextMe);
    setBilling(nextBilling);
    setMsg("دورهٔ آزمایشی Pro شروع شد.");
  }, "دورهٔ آزمایشی شروع نشد.");
  const openCheckout = (interval: "monthly" | "annual") => billingAction(async () => {
    window.location.assign((await api.billingCheckout(interval, crypto.randomUUID())).url);
  }, "صفحهٔ پرداخت باز نشد.");
  const openBillingPortal = () => billingAction(async () => {
    window.location.assign((await api.billingPortal()).url);
  }, "مدیریت اشتراک باز نشد.");
  const price = (minor: number | null, currency: string) => {
    if (minor === null || !currency) return "";
    const format = new Intl.NumberFormat("fa-IR", { style: "currency", currency });
    return format.format(minor / 10 ** (format.resolvedOptions().maximumFractionDigits ?? 2));
  };

  const back = () => {
    setSection("main");
    setErr("");
  };
  const trashCount = trashQ.data?.batches.length ?? 0;
  const timeSheetValue = timeTarget === "morning" ? morningTime : timeTarget === "night" ? nightTime : timeTarget === "quietStart" ? quiet.start : timeTarget === "quietEnd" ? quiet.end : null;
  const timeSheetTitle = timeTarget === "morning" ? "ساعت مرور صبح" : timeTarget === "night" ? "ساعت جمع‌بندی شب" : timeTarget === "quietStart" ? "شروع سکوت" : "پایان سکوت";

  return (
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/40 pt-[env(safe-area-inset-top)] backdrop-blur-[2px] sm:items-center" onClick={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="account-settings-title"
        className="flex max-h-[92dvh] w-full flex-col overflow-hidden rounded-t-3xl border border-border bg-canvas text-ink shadow-xl safe-pb sm:max-w-lg sm:rounded-2xl"
        dir="rtl"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="shrink-0 space-y-3 border-b border-border bg-surface px-4 pb-3 pt-3">
          <div className="flex items-center gap-2">
            {section !== "main" && (
              <button type="button" onClick={back} aria-label="بازگشت" className="-ms-2 flex h-11 w-11 items-center justify-center rounded-xl text-ink-secondary hover:bg-surface-subtle">
                <ArrowRight className="h-5 w-5" />
              </button>
            )}
            <h3 id="account-settings-title" className="flex-1 text-base font-bold text-ink">
              {section === "main" ? "تنظیمات" : SECTION_TITLE[section]}
            </h3>
            <button type="button" onClick={onClose} aria-label="بستن" className="-me-2 flex h-11 w-11 items-center justify-center rounded-xl text-ink-secondary hover:bg-surface-subtle">
              <X className="h-5 w-5" />
            </button>
          </div>
          {section === "main" && (
            <Segmented<Tab>
              label="بخش‌های تنظیمات"
              value={tab}
              onChange={setTab}
              options={[
                { value: "account", label: "حساب" },
                { value: "customize", label: "یادآوری‌ها" },
                { value: "assistant", label: "دستیار" },
              ]}
            />
          )}
          {(msg || err) && (
            <p role={err ? "alert" : "status"} className={cn("rounded-xl px-3 py-2 text-xs font-semibold", err ? "bg-danger-soft/50 text-danger" : "bg-accent-soft text-accent")}>
              {err || msg}
            </p>
          )}
        </header>

        <div className="flex-1 space-y-5 overflow-y-auto overscroll-contain px-4 py-4">

          {showAccountMain && (
            <>
              <div className="flex items-center gap-3 px-1">
                <span aria-hidden className="flex h-12 w-12 shrink-0 items-center justify-center rounded-full bg-accent-soft text-lg font-bold uppercase text-accent">
                  {(me?.email || "?").slice(0, 1)}
                </span>
                <div className="min-w-0">
                  <p className="truncate text-sm font-semibold text-ink" dir="ltr">{me?.email}</p>
                  <p className="text-xs text-ink-muted">طرح {plan?.name || "رایگان"}</p>
                </div>
              </div>

              <Group title="حساب">
                <Row label="ایمیل" onClick={() => setSection("email")} />
                <Row label="رمز عبور" onClick={() => setSection("password")} />
                <Row label="دستگاه‌های واردشده" onClick={() => setSection("sessions")} />
                {staff && <Row label="کاربران" onClick={onOpenAdmin} />}
              </Group>

              <Group title="طرح و مصرف">
                <Row label="هوش مصنوعی این ماه" value={faDigits(aiLimit ? `${aiUsed} از ${aiLimit}` : String(aiUsed))}>
                  {aiLimit ? (
                    <div className="h-1.5 overflow-hidden rounded-full bg-surface-subtle" aria-hidden>
                      <div className="h-full rounded-full bg-accent" style={{ width: `${Math.min(100, (aiUsed / aiLimit) * 100)}%` }} />
                    </div>
                  ) : null}
                </Row>
                {billing?.subscription.trial_active && billing.subscription.trial_ends_at && (
                  <Row label="دورهٔ آزمایشی Pro" value={`تا ${formatInstant(billing.subscription.trial_ends_at, { dateStyle: "medium" })}`} />
                )}
                {billing?.trial_offer.eligible && (
                  <Row label={`Pro را ${faDigits(String(billing.trial_offer.days))} روز امتحان کنید`}>
                    <button type="button" disabled={billingBusy} onClick={() => void startTrial()} className={primary}>شروع دورهٔ آزمایشی</button>
                  </Row>
                )}
                {!billing?.checkout.blocked_by_subscription && (billing?.checkout.monthly_available || billing?.checkout.annual_available) && (
                  <Row label="خرید Pro">
                    <div className="grid grid-cols-2 gap-2">
                      {billing.checkout.monthly_available && (
                        <button type="button" disabled={billingBusy} onClick={() => void openCheckout("monthly")} className="min-h-11 rounded-xl border border-border text-xs font-semibold text-ink hover:bg-surface-subtle disabled:opacity-50">
                          ماهانه · {price(billing.checkout.monthly_price_minor, billing.checkout.currency)}
                        </button>
                      )}
                      {billing.checkout.annual_available && (
                        <button type="button" disabled={billingBusy} onClick={() => void openCheckout("annual")} className="min-h-11 rounded-xl border border-border text-xs font-semibold text-ink hover:bg-surface-subtle disabled:opacity-50">
                          سالانه · {price(billing.checkout.annual_price_minor, billing.checkout.currency)}
                        </button>
                      )}
                    </div>
                  </Row>
                )}
                {billing?.portal_available && <Row label="مدیریت اشتراک" onClick={() => void openBillingPortal()} />}
                {billingError && <Row label={<span className="text-danger">{billingError}</span>} />}
              </Group>

              {staff && <UsageCard />}

              <GoogleCalendarSettings enabled={calendarSyncEnabled} mirroringEnabled={calendarMirroringEnabled} callbackStatus={calendarCallbackStatus} />

              <Group title="داده‌ها">
                <Row label="سطل زباله" value={trashCount ? faDigits(String(trashCount)) : "خالی"} onClick={() => setSection("trash")} />
                <Row label="دریافت داده‌ها و حذف حساب" onClick={() => setSection("data")} />
              </Group>

              {onHelp && (
                <Group>
                  <Row label="راهنما" onClick={onHelp} />
                </Group>
              )}

              <button type="button" onClick={onRequestLogout} className="min-h-[48px] w-full rounded-2xl border border-border bg-surface text-sm font-semibold text-danger hover:bg-danger-soft/30">
                خروج از حساب
              </button>
              <p className="text-center text-[11px] text-ink-muted">نسخهٔ {faDigits(APP_VERSION)}</p>
            </>
          )}

          {tab === "customize" && section === "main" && (
            <>
              {pushReady ? (
                <Group hint={scheduledPushAvailable && scheduledPushSubscribed && onDisableScheduledPush ? (
                  <button type="button" onClick={onDisableScheduledPush} className="text-ink-muted underline-offset-2 hover:underline">خاموش کردن یادآوری روی این دستگاه</button>
                ) : undefined}>
                  <Row
                    label="یادآوری روی این گوشی روشن است"
                    control={onAskNotifications ? (
                      <button type="button" onClick={() => { setErr(""); onAskNotifications(); }} className="min-h-10 shrink-0 rounded-xl bg-surface-subtle px-3 text-xs font-semibold text-ink hover:bg-accent-soft">آزمایش</button>
                    ) : undefined}
                  />
                </Group>
              ) : (
                <div className="space-y-3 rounded-2xl border border-warning/40 bg-warning-soft p-4" role="status">
                  <p className="text-sm font-semibold text-ink">یادآوری روی این گوشی خاموش است</p>
                  <p className="text-xs leading-6 text-ink-secondary">
                    {effectivePermission === "denied"
                      ? "اجازهٔ اعلان رد شده. در تنظیمات گوشی › اعلان‌ها › Magic Planner اجازه بدهید، بعد دکمهٔ زیر را بزنید."
                      : effectivePermission === "unsupported"
                        ? "این مرورگر اعلان ندارد. در iPhone برنامه را از Safari به صفحهٔ اصلی اضافه کنید و از همان‌جا باز کنید."
                        : !effectiveServerReady
                          ? "سرور هنوز آماده نیست؛ کمی بعد دوباره امتحان کنید."
                          : "بدون آن، یادآوری کارها و مرور صبح و شب نمی‌رسند."}
                  </p>
                  {onAskNotifications && (
                    <button type="button" onClick={() => { setErr(""); onAskNotifications(); }} className={primary}>روشن کردن یادآوری</button>
                  )}
                </div>
              )}

              {staff && (
                <details className="rounded-2xl border border-border bg-surface px-4 py-3 text-xs">
                  <summary className="cursor-pointer text-ink-muted">عیب‌یابی اعلان (فقط مدیر)</summary>
                  <dl className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1.5 text-ink-secondary">
                    <dt>مجوز</dt><dd className="text-ink">{effectivePermission || "—"}</dd>
                    <dt>ثبت دستگاه</dt><dd className="text-ink">{effectiveDeviceSubscribed ? "بله" : "نه"}</dd>
                    <dt>سرور</dt><dd className="text-ink">{effectiveServerReady ? "آماده" : "آماده نیست"}</dd>
                    <dt>کارهای ساعت‌دار</dt><dd className="text-ink">{pushStatus?.capabilities?.scheduled_items ? "فعال" : "غیرفعال"}</dd>
                    <dt>آخرین آزمایش</dt><dd className="text-ink">{lastTestResult || "—"}</dd>
                    <dt>آخرین ارسال</dt><dd className="text-ink">{(notificationState?.last_delivery || pushStatus?.last_delivery)?.status || "—"}</dd>
                  </dl>
                </details>
              )}

              <Group title="هر روز">
                <Row
                  label="مرور صبح"
                  sub="فهرست کارهای امروز"
                  control={
                    <>
                      <TimeChip value={faDigits(morningTime)} label={`ساعت مرور صبح ${faDigits(morningTime)}`} disabled={!morningOn} onClick={() => setTimeTarget("morning")} />
                      <Switch label="مرور صبح" checked={morningOn} onChange={(next) => void save({ morning_digest_enabled: next }, next ? "مرور صبح روشن شد." : "مرور صبح خاموش شد.")} />
                    </>
                  }
                />
                <Row
                  label="جمع‌بندی شب"
                  sub="کارهای باز، برای فردا"
                  control={
                    <>
                      <TimeChip value={faDigits(nightTime)} label={`ساعت جمع‌بندی شب ${faDigits(nightTime)}`} disabled={!nightOn} onClick={() => setTimeTarget("night")} />
                      <Switch label="جمع‌بندی شب" checked={nightOn} onChange={(next) => void save({ night_summary_enabled: next }, next ? "جمع‌بندی شب روشن شد." : "جمع‌بندی شب خاموش شد.")} />
                    </>
                  }
                />
              </Group>


              <Group title="تعویق یادآوری" hint="دکمهٔ «بعداً» روی اعلان، یادآوری را این‌قدر عقب می‌برد.">
                <Row label="مدت تعویق">
                  <Segmented label="مدت تعویق" value={me?.snooze_default_minutes ?? 15} options={SNOOZE_CHOICES}
                    onChange={(next) => void save({ snooze_default_minutes: next }, "مدت تعویق ذخیره شد.")} />
                </Row>
              </Group>

              <Group title="ساعات سکوت" hint="در این بازه اعلانی نمی‌آید، جز یادآوری‌هایی که خودتان ساعتش را گذاشته‌اید.">
                <Row
                  label="بی‌صدا"
                  control={
                    <span className="flex items-center gap-1.5 text-xs text-ink-muted">
                      از <TimeChip value={faDigits(quiet.start)} label={`شروع سکوت ${faDigits(quiet.start)}`} onClick={() => setTimeTarget("quietStart")} />
                      تا <TimeChip value={faDigits(quiet.end)} label={`پایان سکوت ${faDigits(quiet.end)}`} onClick={() => setTimeTarget("quietEnd")} />
                    </span>
                  }
                />
              </Group>

              <Group>
                <Row label="منطقهٔ زمانی" value={`${zoneLabel(timezoneValue)} · ${zoneClock(timezoneValue, new Date())}`} onClick={() => setSection("timezone")} />
              </Group>

              <TimeSheet
                open={timeTarget !== null}
                onClose={() => setTimeTarget(null)}
                title={timeSheetTitle}
                value={timeSheetValue}
                onChange={(value) => { if (timeTarget) void pickTime(timeTarget, value); }}
                testId="settings-time-sheet"
              />
            </>
          )}

          {tab === "assistant" && section === "main" && (
            <AssistantSettings
              onMemory={onPersonalContext}
              onInterview={onInterview}
              onNotes={() => setSection("memories")}
              notesCount={memories.length}
            />
          )}

          {section === "timezone" && (
            <div className="space-y-3">
              <p className="text-xs leading-6 text-ink-muted">«امروز»، سررسیدها، یادآوری‌ها و ساعات سکوت با ساعت همین منطقه حساب می‌شوند.</p>
              <TimeZonePicker value={timezoneValue} onChange={(zone) => void save({ timezone: zone }, `منطقهٔ زمانی: ${zoneLabel(zone)}`).then((ok) => ok && back())} />
            </div>
          )}

          {section === "trash" && <TrashCard onRestored={() => { onTrashRestored?.(); void trashQ.refetch(); }} />}

          {section === "data" && <AccountLifecycle />}

          {section === "memories" && (
            <div className="space-y-3">
              <p className="text-xs leading-6 text-ink-muted">چیزهایی که می‌خواهید دستیار همیشه بداند. دستیار هم پیش از به خاطر سپردن چیزی، اول از شما می‌پرسد.</p>
              <form
                className="flex gap-2"
                onSubmit={async (e) => {
                  e.preventDefault();
                  const text = memDraft.trim();
                  if (!text) return;
                  setBusy(true);
                  setErr("");
                  try {
                    const row = await api.addMemory(text);
                    setMemories((cur) => [{ id: row.id, content: row.content }, ...cur]);
                    setMemDraft("");
                  } catch (e2) {
                    setErr(e2 instanceof Error ? e2.message : "ذخیره نشد.");
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                <input value={memDraft} onChange={(e) => setMemDraft(e.target.value)} maxLength={500} placeholder="مثلاً: صبح‌ها تمرکزم بیشتر است"
                  aria-label="یادداشت تازه" className="min-w-0 flex-1 rounded-xl border border-border bg-surface px-3 text-base text-ink placeholder:text-ink-muted focus:outline-none focus:ring-2 focus:ring-accent/40" />
                <button type="submit" disabled={busy || !memDraft.trim()} className="min-h-[48px] shrink-0 rounded-xl bg-accent px-4 text-sm font-semibold text-accent-ink disabled:opacity-40">افزودن</button>
              </form>
              {memories.length > 0 && (
                <Group>
                  {memories.map((m) => (
                    <Row key={m.id} label={<span className="font-normal leading-6">{m.content}</span>}
                      control={
                        <button type="button" aria-label="حذف یادداشت" onClick={async () => { await api.deleteMemory(m.id); setMemories((cur) => cur.filter((x) => x.id !== m.id)); }}
                          className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl text-ink-muted hover:bg-danger-soft/40 hover:text-danger">
                          <X className="h-4 w-4" />
                        </button>
                      } />
                  ))}
                </Group>
              )}
            </div>
          )}

          {section === "password" && (
            <form
              className="space-y-3"
              onSubmit={async (e) => {
                e.preventDefault();
                setBusy(true);
                setErr("");
                try {
                  setSession(await api.changePassword({ current_password: current, password: pw1, password_confirm: pw2 }));
                  onMe(await api.me());
                  setMsg("رمز عوض شد. دستگاه‌های دیگر خارج شدند.");
                  setSection("main");
                  setCurrent("");
                  setPw1("");
                  setPw2("");
                } catch (e2) {
                  setErr(e2 instanceof Error ? e2.message : "خطا");
                } finally {
                  setBusy(false);
                }
              }}
            >
              {me?.has_password && (
                <Field label="رمز فعلی">
                  <input type="password" required name="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} autoComplete="current-password" className={field} dir="ltr" />
                </Field>
              )}
              <Field label="رمز تازه (دست‌کم ۸ نویسه)">
                <input type="password" required minLength={8} name="new-password" value={pw1} onChange={(e) => setPw1(e.target.value)} autoComplete="new-password" className={field} dir="ltr" />
              </Field>
              <Field label="تکرار رمز تازه">
                <input type="password" required minLength={8} name="new-password-confirm" value={pw2} onChange={(e) => setPw2(e.target.value)} autoComplete="new-password" className={field} dir="ltr" />
              </Field>
              <button disabled={busy} className={primary}>ذخیرهٔ رمز</button>
            </form>
          )}

          {section === "email" && (
            <div className="space-y-3">
              <p className="text-xs text-ink-muted">ایمیل فعلی: <span dir="ltr" className="font-medium text-ink">{me?.email}</span></p>
              {!emailHint ? (
                <form
                  className="space-y-3"
                  onSubmit={async (e) => {
                    e.preventDefault();
                    setBusy(true);
                    setErr("");
                    try {
                      const r = await api.changeEmail(newEmail.trim(), emailPw);
                      setEmailHint(r.dev_code ? `کد توسعه: ${r.dev_code}` : r.message);
                    } catch (e2) {
                      setErr(e2 instanceof Error ? e2.message : "خطا");
                    } finally {
                      setBusy(false);
                    }
                  }}
                >
                  <Field label="ایمیل تازه">
                    <input type="email" name="email" value={newEmail} onChange={(e) => setNewEmail(e.target.value)} className={field} dir="ltr" />
                  </Field>
                  <Field label="رمز فعلی">
                    <input type="password" name="current-password" value={emailPw} onChange={(e) => setEmailPw(e.target.value)} className={field} dir="ltr" autoComplete="current-password" />
                  </Field>
                  <button disabled={busy} className={primary}>فرستادن کد به ایمیل تازه</button>
                </form>
              ) : (
                <form
                  className="space-y-3"
                  onSubmit={async (e) => {
                    e.preventDefault();
                    setBusy(true);
                    setErr("");
                    try {
                      onMe(await api.confirmEmail(newEmail.trim(), emailCode.trim()));
                      setMsg("ایمیل عوض شد.");
                      setSection("main");
                      setEmailHint("");
                      setEmailCode("");
                    } catch (e2) {
                      setErr(e2 instanceof Error ? e2.message : "خطا");
                    } finally {
                      setBusy(false);
                    }
                  }}
                >
                  <p className="text-xs text-ink-secondary">{emailHint}</p>
                  <Field label="کد شش‌رقمی">
                    <input value={emailCode} onChange={(e) => setEmailCode(e.target.value)} maxLength={6} inputMode="numeric" autoComplete="one-time-code" className={field} dir="ltr" />
                  </Field>
                  <button disabled={busy || emailCode.length < 6} className={primary}>تأیید ایمیل تازه</button>
                </form>
              )}
            </div>
          )}

          {section === "sessions" && (
            <div className="space-y-3">
              <Group>
                {sessions.filter((s) => s.active).map((s) => (
                  <Row
                    key={s.id}
                    label={mine === s.id ? "همین دستگاه" : (s.user_agent || "دستگاه ناشناس").slice(0, 48)}
                    sub={`${s.ip || "—"} · ${formatInstant(s.last_seen_at)}`}
                    control={mine !== s.id ? (
                      <button type="button" onClick={async () => { await api.revokeSession(s.id); void loadSessions(); }}
                        className="min-h-10 shrink-0 rounded-xl px-3 text-xs font-semibold text-danger hover:bg-danger-soft/40">خارج کردن</button>
                    ) : undefined}
                  />
                ))}
              </Group>
              <button
                type="button"
                className="min-h-[48px] w-full rounded-2xl border border-border bg-surface text-sm font-semibold text-danger hover:bg-danger-soft/30"
                onClick={async () => {
                  await onBeforeLogout?.();
                  await api.logout("all");
                  onLogout();
                }}
              >
                خروج از همهٔ دستگاه‌ها
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
