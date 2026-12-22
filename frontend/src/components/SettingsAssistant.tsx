import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Pause, Play, RotateCcw } from "lucide-react";
import { Group, Row, Segmented } from "./settings/ui";
import { api, type AssistantModelOption, type AssistantPrefs } from "../api";
import { cn } from "../lib/utils";

const fa = new Intl.NumberFormat("fa-IR");
const money = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 3 });
const VOICE_LABELS: Record<string, { name: string; tone: string }> = {
  marin: { name: "مارین", tone: "زنانه، گرم" },
  cedar: { name: "سدار", tone: "مردانه، آرام" },
  coral: { name: "کورال", tone: "زنانه، روشن" },
  sage: { name: "سیج", tone: "زنانه، نرم" },
  shimmer: { name: "شیمر", tone: "زنانه، شاد" },
  alloy: { name: "آلوی", tone: "خنثی" },
  ash: { name: "اَش", tone: "مردانه، صاف" },
  ballad: { name: "بالاد", tone: "مردانه، نرم" },
  echo: { name: "اکو", tone: "مردانه، آرام" },
  verse: { name: "ورس", tone: "مردانه، پرانرژی" },
};
const VOICE_ORDER = Object.keys(VOICE_LABELS);
const EFFORT_LABELS: Record<string, { label: string; hint: string }> = {
  low: { label: "کم", hint: "سریع‌ترین و ارزان‌ترین" },
  medium: { label: "متوسط", hint: "برای بیشتر کارها" },
  high: { label: "زیاد", hint: "برنامه‌ریزی‌های پیچیده" },
  xhigh: { label: "خیلی زیاد", hint: "کندتر و گران‌تر" },
};

const dollars = (microusd: number) => `${money.format(Math.round(microusd / 1000) / 1000)} دلار`;

/**
 * The assistant tab: what it knows, how it sounds, how hard it thinks. Each change saves at once.
 * Models that cannot be chosen yet are not shown; with one model there is nothing to pick.
 */
export function AssistantSettings({ onMemory, onInterview, onNotes, notesCount = 0 }: { onMemory?: () => void; onInterview?: () => void; onNotes?: () => void; notesCount?: number }) {
  const qc = useQueryClient();
  const prefsQ = useQuery({ queryKey: ["assistant-prefs"], queryFn: api.coachPrefs, retry: false });
  const [saved, setSaved] = useState("");
  const [error, setError] = useState("");
  const [voiceOpen, setVoiceOpen] = useState(false);
  const prefs = prefsQ.data;

  const save = async (body: Partial<Pick<AssistantPrefs, "realtime_voice" | "realtime_thinking" | "assistant_model">>, label: string) => {
    setError("");
    setSaved("");
    qc.setQueryData<AssistantPrefs>(["assistant-prefs"], (current) => (current ? { ...current, ...body } : current));
    try {
      const next = await api.saveCoachPrefs(body);
      qc.setQueryData(["assistant-prefs"], next);
      setSaved(`${label} ذخیره شد؛ از گفتگوی بعدی.`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "ذخیره نشد.");
      void prefsQ.refetch();
    }
  };

  const memory = (onMemory || onNotes || onInterview) && (
    <Group title="حافظه">
      {onMemory && <Row label="دستیار من چه می‌داند" sub="نقش‌ها، حوزه‌ها و ترجیح‌ها؛ قابل اصلاح" onClick={onMemory} />}
      {onNotes && <Row label="یادداشت‌ها" value={notesCount ? fa.format(notesCount) : undefined} onClick={onNotes} />}
      {onInterview && <Row label="تکمیل آشنایی با دستیار" onClick={onInterview} />}
    </Group>
  );

  if (prefsQ.isLoading) return <div className="space-y-5">{memory}<p className="text-sm text-ink-muted">در حال بارگذاری…</p></div>;
  if (!prefs) return <div className="space-y-5">{memory}<p className="text-sm text-danger" role="alert">تنظیمات دستیار نیامد. دوباره امتحان کنید.</p></div>;
  const models: AssistantModelOption[] = (prefs.models || []).filter((option) => option.enabled !== false);
  const levels = prefs.thinking_levels || ["low", "medium", "high", "xhigh"];
  const voices = (prefs.voices || VOICE_ORDER).slice().sort((x, y) => VOICE_ORDER.indexOf(x) - VOICE_ORDER.indexOf(y));
  const voice = VOICE_LABELS[prefs.realtime_voice] || { name: prefs.realtime_voice, tone: "" };

  return (
    <div className="space-y-5">
      {(saved || error) && <p role={error ? "alert" : "status"} className={cn("rounded-xl px-3 py-2 text-xs font-semibold", error ? "bg-danger-soft/50 text-danger" : "bg-accent-soft text-accent")}>{error || saved}</p>}
      {memory}

      <Group title="صدا">
        <Row label={voice.name} sub={voice.tone} value={voiceOpen ? "بستن" : "تغییر"} onClick={() => setVoiceOpen((open) => !open)} />
        {voiceOpen && (
          <div className="px-2">
            <VoicePicker voices={voices} value={prefs.realtime_voice} onSelect={(next) => void save({ realtime_voice: next }, "صدا")} />
          </div>
        )}
      </Group>

      <Group title="میزان فکر کردن" hint={EFFORT_LABELS[prefs.realtime_thinking]?.hint}>
        <Row label="پیش از پاسخ چقدر فکر کند">
          <Segmented label="میزان فکر کردن" value={prefs.realtime_thinking}
            options={levels.map((level) => ({ value: level, label: EFFORT_LABELS[level]?.label || level }))}
            onChange={(level) => void save({ realtime_thinking: level }, "میزان فکر کردن")} />
        </Row>
      </Group>

      {models.length > 1 && (
        <Group title="مدل">
          <Row label="مدلی که پشت دستیار فکر می‌کند">
            <Segmented<string> label="مدل" value={prefs.assistant_model || ""}
              options={models.map((option) => ({ value: option.model, label: option.label }))}
              onChange={(model) => void save({ assistant_model: model }, "مدل")} />
          </Row>
        </Group>
      )}
    </div>
  );
}

/** This month's AI cost (money first), then tokens and live minutes, with the reset date. */
export function UsageCard() {
  const usageQ = useQuery({ queryKey: ["my-usage"], queryFn: api.myUsage, retry: false, staleTime: 60_000 });
  const data = usageQ.data;
  if (usageQ.isLoading) return null;
  if (!data) return null;
  const resets = new Intl.DateTimeFormat("fa-IR-u-ca-persian", { day: "numeric", month: "long" }).format(new Date(`${data.resets_on}T00:00:00Z`));
  const tokens = data.totals.input_tokens + data.totals.output_tokens;
  return (
    <section className="space-y-2 rounded-2xl border border-border bg-surface p-4" aria-labelledby="usage-title" data-testid="usage-card">
      <div className="flex items-baseline justify-between gap-2">
        <h4 id="usage-title" className="text-sm font-bold text-ink">مصرف هوش مصنوعی این ماه</h4>
        <span className="text-[11px] text-ink-muted">از نو: {resets}</span>
      </div>
      <p className="text-2xl font-bold tabular-nums text-ink">≈ {dollars(data.totals.cost_microusd)}</p>
      <p className="text-xs text-ink-secondary">
        {fa.format(tokens)} توکن ({fa.format(data.totals.input_tokens)} ورودی · {fa.format(data.totals.output_tokens)} خروجی)
        {data.totals.live_seconds > 0 ? ` · ${fa.format(Math.round(data.totals.live_seconds / 60))} دقیقه گفتگوی زنده` : ""}
      </p>
      {data.models.length > 0 && (
        <details className="text-xs">
          <summary className="cursor-pointer text-ink-muted">جزئیات هر مدل</summary>
          <ul className="mt-2 space-y-1">
            {data.models.map((row) => (
              <li key={`${row.service}-${row.model}`} className="flex justify-between gap-2 text-ink-secondary">
                <span dir="ltr">{row.model}</span>
                <span>{dollars(row.cost_microusd)} · {row.service === "realtime" || row.service === "transcription" ? `${fa.format(Math.round(row.duration_seconds / 60))} دقیقه` : `${fa.format(row.input_tokens + row.output_tokens)} توکن`}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
      <p className="text-[11px] text-ink-muted">تخمینی است و از فهرست قیمت OpenAI حساب می‌شود.</p>
    </section>
  );
}

/** Trash: deleted items stay 30 days and come back with everything under them. */
export function TrashCard({ onRestored }: { onRestored?: () => void }) {
  const trashQ = useQuery({ queryKey: ["trash"], queryFn: api.trash, retry: false });
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  useEffect(() => { if (message) { const timer = window.setTimeout(() => setMessage(""), 3000); return () => window.clearTimeout(timer); } }, [message]);
  const batches = trashQ.data?.batches || [];
  const restore = async (batchId: string) => {
    setBusy(batchId);
    try {
      const result = await api.restoreTrash(batchId);
      setMessage(result.detached ? "برگشت؛ والدش هنوز حذف است، پس بدون والد برگشت." : "برگشت.");
      await trashQ.refetch();
      onRestored?.();
    } catch { setMessage("برنگشت. دوباره امتحان کنید."); } finally { setBusy(null); }
  };
  return (
    <section className="space-y-2 rounded-2xl border border-border bg-surface p-4" aria-label="سطل زباله">
      <p className="text-xs text-ink-muted">موارد حذف‌شده {fa.format(trashQ.data?.keep_days ?? 30)} روز اینجا می‌مانند و با همهٔ زیرمجموعه‌ها برمی‌گردند.</p>
      {message && <p role="status" className="text-xs font-semibold text-accent">{message}</p>}
      {batches.length === 0 ? (
        <p className="text-sm text-ink-secondary">خالی است.</p>
      ) : (
        <ul className="divide-y divide-border">
          {batches.map((batch) => (
            <li key={batch.batch_id} className="flex items-center justify-between gap-3 py-2">
              <span className="min-w-0">
                <span className="block truncate text-sm text-ink">{batch.title}</span>
                <span className="text-[11px] text-ink-muted">{batch.count > 1 ? `با ${fa.format(batch.count - 1)} زیرمجموعه` : "تکی"}</span>
              </span>
              <button type="button" disabled={busy === batch.batch_id} onClick={() => void restore(batch.batch_id)} className="flex min-h-10 shrink-0 items-center gap-1 rounded-xl border border-border px-3 text-xs font-semibold text-ink disabled:opacity-50">
                <RotateCcw className="h-3.5 w-3.5" aria-hidden />بازگردانی
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/** Each voice can be heard before choosing it: one short Persian line per voice, served from /voices/<voice>.mp3. */
export function VoicePicker({ voices, value, onSelect }: { voices: string[]; value: string; onSelect: (voice: string) => void }) {
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const [playing, setPlaying] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);

  useEffect(() => () => { audioRef.current?.pause(); }, []);

  const toggle = (voice: string) => {
    const current = audioRef.current;
    if (playing === voice && current) {
      current.pause();
      setPlaying(null);
      return;
    }
    current?.pause();
    const audio = new Audio(`/voices/${voice}.mp3`);
    audioRef.current = audio;
    audio.onended = () => setPlaying((now) => (now === voice ? null : now));
    audio.onerror = () => { setFailed(voice); setPlaying(null); };
    setFailed(null);
    setPlaying(voice);
    void audio.play().catch(() => { setFailed(voice); setPlaying(null); });
  };

  return (
    <section aria-label="انتخاب صدا">
      <ul role="radiogroup" aria-label="صدا" className="divide-y divide-border">
        {voices.map((voice) => {
          const on = value === voice;
          const label = VOICE_LABELS[voice] || { name: voice, tone: "" };
          return (
            <li key={voice} className="flex items-center gap-2 py-1.5">
              <button type="button" role="radio" aria-checked={on} onClick={() => onSelect(voice)}
                className={cn("flex min-h-12 min-w-0 flex-1 items-center gap-3 rounded-xl px-2 text-start", on ? "bg-accent-soft/50" : "hover:bg-surface-subtle")}>
                <span aria-hidden className={cn("flex h-5 w-5 shrink-0 items-center justify-center rounded-full border-2", on ? "border-accent bg-accent text-accent-ink" : "border-border")}>
                  {on && <Check className="h-3 w-3" />}
                </span>
                <span className="min-w-0">
                  <span className="block text-sm font-semibold text-ink">{label.name}</span>
                  <span className="block text-[11px] text-ink-muted">{label.tone}{failed === voice ? " · پخش نشد" : ""}</span>
                </span>
              </button>
              <button type="button" onClick={() => toggle(voice)} aria-label={playing === voice ? `توقف نمونهٔ ${label.name}` : `پخش نمونهٔ ${label.name}`}
                className={cn("flex h-11 w-11 shrink-0 items-center justify-center rounded-full border", playing === voice ? "border-accent bg-accent text-accent-ink" : "border-border text-ink hover:bg-surface-subtle")}>
                {playing === voice ? <Pause className="h-4 w-4" /> : <Play className="h-4 w-4" />}
              </button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
