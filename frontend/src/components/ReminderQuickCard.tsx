/**
 * One-screen answer to a reminder: انجام شد / کنار گذاشته شده / یادآوری دوباره بعد از …
 *
 * Opens when a reminder notification is tapped (iPhone shows no notification buttons, so this
 * is its only quick path) and in place while the app is open. It reads and acts with the push's
 * own action token, so it never needs the item list to be loaded.
 */
import { useEffect, useState } from "react";
import { faDigits } from "../jalali";
import { BellRing, Clock3, ChevronLeft } from "lucide-react";
import { api, type ReminderAction, type ReminderActResult, type ReminderPreview } from "../api";
import { formatInstant } from "../timezone";
import { LookIcon, STATUS_LOOK } from "../statusStyle";
import { MetaChip } from "./MetaChip";
import { Sheet } from "./Sheet";

const KICKER: Record<ReminderPreview["kind"], string> = {
  nudge: "مهم‌ترین کار امروز",
  snooze: "یادآوری دوباره",
  explicit_time: "یادآوری کار",
  due_fallback: "یادآوری کار",
};

function resultLine(result: ReminderActResult): string {
  if (result.already) {
    if (result.status === "done") return "این کار قبلاً انجام شده بود.";
    if (result.status === "dropped") return "این کار قبلاً کنار گذاشته شده بود.";
    return "این یادآوری قبلاً جواب گرفته بود.";
  }
  if (result.action === "done") return "کار انجام شد.";
  if (result.action === "dropped") return "کار کنار گذاشته شد.";
  if (result.snoozed_until) {
    return `ساعت ${formatInstant(result.snoozed_until, { timeStyle: "short" })} دوباره یادآوری می‌کنم.`;
  }
  return "ثبت شد.";
}

function settledLine(preview: ReminderPreview): string | null {
  if (preview.routine_state === "paused") return "تکرار این کار فعلاً متوقف است.";
  if (preview.routine_state === "ended") return "تکرار این کار پایان یافته است.";
  if (preview.status === "done") return "این کار انجام شده است.";
  if (preview.status === "dropped") return "این کار کنار گذاشته شده است.";
  if (preview.acted_action === "snooze") return "این یادآوری قبلاً به بعد موکول شد.";
  if (preview.acted_action) return "این یادآوری قبلاً جواب گرفته است.";
  return null;
}

export function ReminderQuickCard({
  token,
  fallbackItemId = null,
  onClose,
  onOpenItem,
  onActed,
}: {
  token: string;
  /** The item the tap was about; offered when the token cannot be read (expired, revoked). */
  fallbackItemId?: string | null;
  onClose: () => void;
  onOpenItem: (itemId: string) => void;
  onActed: (result: ReminderActResult) => void;
}) {
  const [preview, setPreview] = useState<ReminderPreview | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [result, setResult] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    setPreview(null);
    setError("");
    setResult(null);
    api.reminderPreview(token)
      .then((next) => live && setPreview(next))
      .catch((err) => live && setError(err instanceof Error ? err.message : "این یادآوری باز نشد."));
    return () => {
      live = false;
    };
  }, [token]);

  useEffect(() => {
    if (!result) return;
    const timer = window.setTimeout(onClose, 1800);
    return () => window.clearTimeout(timer);
  }, [result, onClose]);

  const act = async (action: ReminderAction, minutes?: number) => {
    const key = action === "snooze" ? `snooze:${minutes}` : action;
    setBusy(key);
    setError("");
    try {
      const response = await api.reminderAct(token, action, minutes);
      onActed(response);
      setResult(resultLine(response));
    } catch (err) {
      setError(err instanceof Error ? err.message : "ثبت نشد. دوباره امتحان کنید.");
    } finally {
      setBusy(null);
    }
  };

  const settled = preview ? settledLine(preview) : null;
  const disabled = Boolean(busy || result);

  return (
    <Sheet
      open
      onClose={onClose}
      title={preview ? KICKER[preview.kind] ?? "یادآوری کار" : "یادآوری"}
      zIndexClass="z-[70]"
      testId="reminder-quick-card"
    >
      <div className="space-y-4" dir="rtl">
        {!preview && !error && <div className="h-24 animate-pulse rounded-2xl bg-surface-subtle" aria-label="در حال بارگذاری" />}

        {preview && (
          <div className="flex items-start gap-3">
            <div className="grid h-12 w-12 shrink-0 place-items-center rounded-2xl bg-accent-soft text-accent">
              <BellRing size={23} aria-hidden />
            </div>
            <div className="min-w-0 flex-1 space-y-2">
              <h3 className="break-words text-xl font-bold leading-8 text-ink">{preview.title}</h3>
              <div className="flex flex-wrap gap-1.5">
                {preview.remind_time && <MetaChip kind="time">{faDigits(preview.remind_time)}</MetaChip>}
                {preview.jalali_due && <MetaChip kind={preview.late ? "late" : "date"}>{faDigits(preview.jalali_due)}</MetaChip>}
                {preview.parent_title && <MetaChip kind="parent">{preview.parent_title}</MetaChip>}
              </div>
            </div>
          </div>
        )}

        {result && (
          <p role="status" className="rounded-xl border border-status-done/40 bg-status-done/10 p-3 text-sm font-semibold text-ink">
            {result}
          </p>
        )}
        {error && (
          <p role="alert" className="rounded-xl border border-danger/40 bg-danger-soft p-3 text-sm text-danger">
            {error}
          </p>
        )}
        {preview && settled && !result && (
          <p className="rounded-xl bg-surface-subtle p-3 text-sm text-ink-secondary">{settled}</p>
        )}

        {preview && !settled && !result && (
          <>
            <button type="button" disabled={disabled} onClick={() => void act("done")}
              className="flex min-h-[52px] w-full items-center justify-center gap-2 rounded-2xl bg-accent text-base font-bold text-accent-ink hover:bg-accent-hover disabled:opacity-50">
              <LookIcon look={STATUS_LOOK.done} size="md" />
              {busy === "done" ? "در حال ثبت…" : "انجام شد"}
            </button>
            <div className="space-y-2 rounded-2xl bg-surface-subtle p-3">
              <p className="flex items-center gap-1.5 text-sm font-bold text-ink"><Clock3 size={16} aria-hidden />یادآوری دوباره</p>
              <div className="grid grid-cols-2 gap-2" role="group" aria-label="یادآوری دوباره">
                {preview.snooze_choices.map((choice) => (
                  <button key={choice.minutes} type="button" disabled={disabled} onClick={() => void act("snooze", choice.minutes)}
                    className={`min-h-12 rounded-xl border text-sm font-semibold disabled:opacity-50 ${choice.minutes === preview.snooze_default
                      ? "border-accent/40 bg-accent-soft text-accent" : "border-border bg-surface text-ink hover:border-accent/50"}`}>
                    {busy === `snooze:${choice.minutes}` ? "…" : faDigits(choice.label)}
                  </button>
                ))}
              </div>
            </div>
          </>
        )}

        <div className="flex gap-2">
          {(preview || (error && fallbackItemId)) && (
            <button
              type="button"
              onClick={() => onOpenItem(preview ? preview.item_id : fallbackItemId!)}
              disabled={!!busy} className="flex min-h-11 flex-1 items-center justify-center gap-1 rounded-xl text-sm font-semibold text-accent hover:bg-accent-soft"
            >
              باز کردن کار <ChevronLeft size={16} aria-hidden />
            </button>
          )}
          {preview && !settled && !result && (
            <button type="button" disabled={disabled} onClick={() => void act("dropped")}
              className="flex min-h-11 flex-1 items-center justify-center gap-1.5 rounded-xl text-xs font-medium text-ink-secondary hover:bg-surface-subtle disabled:opacity-50">
              <LookIcon look={STATUS_LOOK.dropped} size="sm" />
              {busy === "dropped" ? "…" : "کنار گذاشتن کار"}
            </button>
          )}
        </div>
      </div>
    </Sheet>
  );
}
