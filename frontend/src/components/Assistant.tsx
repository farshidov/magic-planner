import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { ArrowRight, AudioLines, Check, History, LoaderCircle, Mic, MicOff, PhoneOff, Send, Sparkles, Square, X } from "lucide-react";
import { ConversationHistory, liveTranscript } from "./ConversationHistory";
import type { Conversation } from "../personal";
import { liveDictationSupported, startStreamingDictation, type StreamingDictation } from "../liveTranscription";
import { api, isAiUnavailable } from "../api";
import { KR_STATUS_OPTIONS } from "../copy";
import { functionOutput, muteOutbound, sendEvent, waitForIce, type RealtimeServerEvent } from "../liveRtc";
import { personalApi, type AssistantMode, type AssistantUsageTotals, type InterviewSession } from "../personal";
import type { CoachDraft } from "../types";
import { micErrorFa } from "../permissions";
import { headsetInput, inputGone, isIOS, keepScreenOn, micLabel, setCallAudioSession } from "../audioRoute";
import { cn } from "../lib/utils";
import { SelectCarousel } from "./SelectCarousel";
import { MetaChip, type MetaKind } from "./MetaChip";
import { FLAG_LOOK, LookIcon } from "../statusStyle";

type Bubble = { id: string; role: "user" | "assistant" | "system"; text: string };
type OpenTurn = { id: string; text: string; lastAt: number; lastEndMs?: number };

/** Same speaker, no long pause (stream clock when present), and nobody else took the floor. */
const TURN_PAUSE_MS = 1200;
const OVERLAP_MS = 500;
export function continuesTurn(open: OpenTurn, { now, startMs, lastIsMine }: { now: number; startMs?: number; lastIsMine: boolean }) {
  const pause = typeof startMs === "number" && typeof open.lastEndMs === "number" ? startMs - open.lastEndMs : now - open.lastAt;
  if (pause > TURN_PAUSE_MS) return false;
  // The other speaker started a bubble after ours: keep ours only for overlapping speech.
  return lastIsMine || now - open.lastAt < OVERLAP_MS;
}
type Phase = "starting" | "connecting" | "live" | "chat" | "offline" | "error";
type SummaryCardRow = NonNullable<InterviewSession["summary"]>["cards"][number];

const fa = new Intl.NumberFormat("fa-IR");

/** Plain-language reason the interview could not start (network vs server). */
export function startErrorFa(reason: unknown): string {
  if (isAiUnavailable(reason)) return reason.message;
  const err = reason as { status?: number; message?: string; name?: string } | null;
  const status = err?.status;
  if (err?.message === "start_timeout") return "سرور دیر جواب داد؛ اینترنت کند است. «تلاش دوباره» را بزنید.";
  if (!status) return "به سرور نرسیدیم؛ اینترنت یا فیلترشکن را بررسی کنید و «تلاش دوباره» را بزنید.";
  if (status === 404) return "دستیار برای این حساب روشن نیست.";
  if (status === 429) return "سقف استفادهٔ امروز پر شده است؛ فردا دوباره امتحان کنید.";
  if (status >= 500) return `خطای سرور (${status})؛ کمی بعد «تلاش دوباره» را بزنید.`;
  return err?.message && !/^[\x00-\x7F]*$/.test(err.message) ? err.message : `دستیار باز نشد (${status}).`;
}

/** A silent outbound audio track for typing-only sessions (no microphone). Close its context on teardown. */
function silentStream(): { stream: MediaStream; context: AudioContext } | null {
  try {
    const Ctx = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctx) return null;
    const ctx = new Ctx();
    const destination = ctx.createMediaStreamDestination();
    const gain = ctx.createGain();
    gain.gain.value = 0;
    const oscillator = ctx.createOscillator();
    oscillator.connect(gain).connect(destination);
    oscillator.start();
    return { stream: destination.stream, context: ctx };
  } catch {
    return null;
  }
}

/**
 * getUserMedia with a timeout. If the browser grants the mic after we gave up, stop that stream at once:
 * a stray open mic keeps the phone in call audio mode (hands-free routing, call volume) until the page dies.
 */
export function acquireMic(ms = 15_000, deviceId?: string): Promise<MediaStream> {
  return new Promise<MediaStream>((resolve, reject) => {
    let timedOut = false;
    const timer = window.setTimeout(() => { timedOut = true; reject(new Error("mic_timeout")); }, ms);
    const audio: MediaTrackConstraints = { echoCancellation: true, noiseSuppression: true, ...(deviceId ? { deviceId: { exact: deviceId } } : {}) };
    navigator.mediaDevices.getUserMedia({ audio }).then(
      (stream) => {
        if (timedOut) { stream.getTracks().forEach((track) => track.stop()); return; }
        window.clearTimeout(timer);
        resolve(stream);
      },
      (error) => { window.clearTimeout(timer); reject(error); },
    );
  });
}

/** How long we wait for GPT-Live to say session.started before giving up on voice. */
const LIVE_CONNECT_MS = 15_000;
/** The first of two attempts (direct+relay, then relay only, or the reverse) gives up sooner. */
const LIVE_FIRST_TRY_MS = 10_000;
/** This device reached GPT-Live only through our TURN relay last time: start relay-only. */
const RELAY_PREF_KEY = "wg_live_relay";

function prefersRelay(): boolean {
  try { return localStorage.getItem(RELAY_PREF_KEY) === "1"; } catch { return false; }
}

function rememberRelay(on: boolean) {
  try {
    if (on) localStorage.setItem(RELAY_PREF_KEY, "1");
    else localStorage.removeItem(RELAY_PREF_KEY);
  } catch { /* storage blocked */ }
}

/** TURN servers from the API (short-lived credentials). Without them the call goes direct, as before. */
async function loadIceServers(): Promise<RTCIceServer[]> {
  try {
    const result = await withTimeout(api.coachRealtimeIce(), 4_000, "ice_timeout");
    return Array.isArray(result.ice_servers) ? result.ice_servers : [];
  } catch {
    return [];
  }
}
/**
 * A call in a hidden page. iOS stops web mic capture in the background, so end it soon. Elsewhere
 * (Android) a hands-free call keeps running with the screen off; only a forgotten one is ended.
 */
const HIDDEN_END_IOS_MS = 20_000;
const HIDDEN_END_MS = 30 * 60_000;
/** iOS mutes capture during an audio route change and often never unmutes: re-acquire after this. */
const MIC_MUTED_RECOVER_MS = 1_500;
const IOS_SCREEN_HINT_KEY = "wg_ios_screen_hint";
/** Draft kinds the assistant itself proposes (propose_work, remember); others have their own confirm UI. */
const RESTORABLE_DRAFT_KINDS = new Set(["coach", "memory"]);

function withTimeout<T>(promise: Promise<T>, ms: number, message: string): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = window.setTimeout(() => reject(new Error(message)), ms);
    promise.then((value) => { window.clearTimeout(timer); resolve(value); }, (error) => { window.clearTimeout(timer); reject(error); });
  });
}

const toman = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 3 });
/** «≈ ۲٫۱ هزار توکن · ۴ دقیقه · ۰٫۰۴ دلار» */
export function usageLine(tokens: number, seconds: number, microusd: number): string {
  const parts: string[] = [];
  if (tokens > 0) parts.push(tokens >= 1000 ? `${toman.format(Math.round(tokens / 100) / 10)} هزار توکن` : `${fa.format(tokens)} توکن`);
  if (seconds > 0) parts.push(seconds >= 60 ? `${fa.format(Math.round(seconds / 60))} دقیقه` : `${fa.format(Math.round(seconds))} ثانیه`);
  parts.push(`${toman.format(Math.round(microusd / 1000) / 1000)} دلار`);
  return `≈ ${parts.join(" · ")}`;
}

/** One-line Persian description of a draft the assistant proposed. */
export interface DraftView {
  /** What kind of change: «وظیفه تازه», «تغییر», «یادم بماند؟». */
  kicker: string;
  title: string;
  /** One line for the chat log after apply. */
  summary: string;
  chips: Array<{ kind: MetaKind; text: string }>;
  flags: Array<"important" | "urgent">;
  changes: string[];
  reason: string;
}

const STATUS_FA: Record<string, string> = { not_started: "شروع نشده", in_progress: "در حال انجام", done: "انجام شده", dropped: "کنار گذاشته شده" };
const LEVEL_FA: Record<string, string> = { objective: "هدف", key_result: "نتیجهٔ کلیدی", initiative: "ابتکار عمل", task: "وظیفه" };

/** Turn a coach draft into labelled parts (kind, title, date / time / parent chips, flags, other changes, reason). */
export function describeDraft(draft: CoachDraft): DraftView {
  const p = draft.proposal as Record<string, unknown>;
  const reason = typeof p.reasoning === "string" ? p.reasoning : "";
  const view = (kicker: string, title: string, rest: Partial<DraftView> = {}): DraftView => ({
    kicker, title, summary: title ? `${kicker}: ${title}` : kicker, chips: [], flags: [], changes: [], reason, ...rest,
  });
  if (draft.kind === "memory" || p.action === "memory") return view("یادم بماند؟", String(p.content || ""));
  if (p.action === "set_current") {
    return view("عدد فعلی", String(p.item_title || ""), {
      changes: [`${faDigits(String(p.metric_current))}${p.metric_target != null ? ` از ${faDigits(String(p.metric_target))}` : ""} ${String(p.metric_unit || "")}`.trim()],
    });
  }
  const chips: DraftView["chips"] = [];
  const flags: DraftView["flags"] = [];
  const changes: string[] = [];
  const fields = (p.fields || {}) as Record<string, unknown>;
  const take = (key: string, value: unknown, editing: boolean) => {
    if (key === "body" && editing && value === "") changes.push("یادداشت پاک می‌شود");
    if (value == null || value === "") return;
    if (key === "parent_title") chips.push({ kind: "parent", text: `«${String(value)}»` });
    else if (key === "body") changes.push(`یادداشت: ${String(value)}`);
    else if (key === "start_on" || key === "end_on") changes.push(`${key === "start_on" ? "شروع" : "پایان"}: ${jalali(String(value))}`);
    else if (key === "due_on" || key === "planned_on") chips.push({ kind: "date", text: (key === "planned_on" ? "روز برنامه " : p.schedule_zone ? "سررسید " : "") + jalali(String(value)) });
    else if (key === "remind_basis") return;
    else if (key === "remind_time") chips.push({ kind: "time", text: faTime(value) });
    else if (key === "importance") { if (Number(value) >= 3) flags.push("important"); else if (editing) changes.push("غیرمهم"); }
    else if (key === "urgency") { if (Number(value) >= 3) flags.push("urgent"); else if (editing) changes.push("غیرفوری"); }
    else if (key === "priority") changes.push(`اولویت: ${PRIORITY[String(value)] || String(value)}`);
    else if (key === "status") changes.push(`وضعیت: ${STATUS_FA[String(value)] || String(value)}`);
    else if (key === "theme") changes.push(`تم: ${String(value)}`);
    else if (key === "okr_status") changes.push(`وضعیت نتیجه: ${KR_STATUS_OPTIONS.find((row) => row.value === value)?.label || String(value)}`);
    else if (key === "title" && editing) changes.push(`عنوان تازه: ${String(value)}`);
    else if (key === "metric_target") changes.push(`هدف عددی: ${faDigits(String(value))} ${String(fields.metric_unit || p.metric_unit || "")}`.trim());
    else if (key === "metric_unit" && fields.metric_target == null) changes.push(`واحد: ${String(value)}`);
    else if (editing && key !== "metric_unit") changes.push(`${key}: ${String(value)}`);
  };
  if (p.schedule_zone) {
    const day = fields.planned_on || fields.due_on || p.planned_on || p.due_on;
    changes.push(`به وقت ⁦${String(p.schedule_zone)} · ${String(day)}⁩`);
  }
  if (p.action === "patch") {
    Object.entries(fields).forEach(([key, value]) => take(key, value, true));
    return view("تغییر", String(p.item_title || ""), { chips, flags, changes });
  }
  ["parent_title", "due_on", "planned_on", "remind_time", "start_on", "end_on", "importance", "urgency", "priority", "status", "theme", "okr_status", "metric_target", "body"].forEach((key) => take(key, p[key], false));
  const level = String(p.okr_level || "task");
  if (level === "initiative" && p.is_project) return view("پروژهٔ مستقل تازه", String(p.title || ""), { chips, flags, changes });
  return view(`${LEVEL_FA[level] || "کار"} تازه`, String(p.title || ""), { chips, flags, changes });
}

function DraftCard({ draft, busy, onAccept, onReject }: { draft: CoachDraft; busy: boolean; onAccept: () => void; onReject: () => void }) {
  const view = describeDraft(draft);
  return (
    <div className="max-h-[48dvh] space-y-2.5 overflow-y-auto rounded-2xl border-2 border-accent bg-surface p-3 shadow-sm [overflow-wrap:anywhere]" role="group" aria-label="پیش‌نویس دستیار" data-testid="assistant-hold">
      <div className="flex items-center justify-between gap-2">
        <span className="rounded-lg bg-accent px-2 py-0.5 text-[11px] font-bold text-accent-ink">{view.kicker}</span>
        <span className="text-[10px] text-ink-muted">پیش‌نویس · بدون تأیید ذخیره نمی‌شود</span>
      </div>
      {view.title && <p className="text-sm font-bold leading-6 text-ink">{view.title}</p>}
      {(view.chips.length > 0 || view.flags.length > 0) && (
        <div className="flex flex-wrap items-center gap-1.5">
          {view.chips.map((chip) => <MetaChip key={`${chip.kind}-${chip.text}`} kind={chip.kind}>{chip.text}</MetaChip>)}
          {view.flags.map((flag) => {
            const look = FLAG_LOOK[flag];
            return <span key={flag} className={cn("inline-flex items-center gap-1 rounded-lg border px-1.5 py-0.5 text-[11px] font-semibold leading-5", look.on)}><LookIcon look={look} size="sm" />{flag === "important" ? "مهم" : "فوری"}</span>;
          })}
        </div>
      )}
      {view.changes.length > 0 && (
        <ul className="space-y-0.5 text-xs leading-6 text-ink-secondary">
          {view.changes.map((line) => <li key={line} className="flex gap-1.5"><span aria-hidden className="text-accent">•</span><span className="min-w-0 whitespace-pre-wrap">{line}</span></li>)}
        </ul>
      )}
      {view.reason && <p className="border-s-2 border-border ps-2 text-[11px] leading-5 text-ink-muted">{view.reason}</p>}
      <div className="flex gap-2 pt-0.5">
        <button type="button" disabled={busy} onClick={onAccept} className="min-h-11 flex-1 rounded-xl bg-accent text-sm font-bold text-accent-ink disabled:opacity-50">تأیید</button>
        <button type="button" disabled={busy} onClick={onReject} className="min-h-11 flex-1 rounded-xl border border-border text-sm font-semibold text-ink disabled:opacity-50">رد</button>
      </div>
    </div>
  );
}

/**
 * The assistant: one voice-first chat. The first time it runs the get-to-know-you interview; after that
 * it explains, delegates changes (each one a draft you confirm here) and learns preferences.
 * GPT-Live talks; its Responses delegation calls tools relayed to `/api/interviews/<id>/tool/`.
 */
export function Assistant({ open, trigger = "user_requested", mode = "auto", initialPrompt = "", onClose, onDone, onLiveChange }: {
  open: boolean;
  trigger?: InterviewSession["trigger"];
  mode?: AssistantMode;
  initialPrompt?: string;
  onClose: () => void;
  onDone?: () => void;
  onLiveChange?: (live: boolean) => void;
}) {
  const [session, setSession] = useState<InterviewSession | null>(null);
  const [threads, setThreads] = useState<Conversation[] | null>(null);
  const [loadingThreads, setLoadingThreads] = useState(false);
  const [transcript] = useState(liveTranscript);
  const history = useRef<InterviewSession["history"]>(undefined);
  const [phase, setPhase] = useState<Phase>("starting");
  const [bubbles, setBubbles] = useState<Bubble[]>([]);
  const [thinking, setThinking] = useState(false);
  const [micMuted, setMicMuted] = useState(false);
  const [micAvailable, setMicAvailable] = useState(true);
  const [text, setText] = useState("");
  const [choice, setChoice] = useState<string[]>([]);
  const [dismissedQuestion, setDismissedQuestion] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [edits, setEdits] = useState<Record<string, { value: unknown; accepted: boolean }>>({});
  const [done, setDone] = useState(false);
  const [hold, setHold] = useState<CoachDraft | null>(null);
  const [holdBusy, setHoldBusy] = useState(false);
  const [usage, setUsage] = useState<AssistantUsageTotals | null>(null);
  const [ended, setEnded] = useState<string>("");
  const promptSent = useRef(false);
  /** Text mode: the delegated model answers over HTTP; no GPT-Live call is opened. */
  /** Seconds since the voice call started (shown small in the header). */
  const [callSeconds, setCallSeconds] = useState(0);
  const dictationRef = useRef<StreamingDictation | null>(null);
  const [dictating, setDictating] = useState(false);
  const dictationBase = useRef("");

  const sessionRef = useRef<InterviewSession | null>(null);
  const usageRef = useRef<AssistantUsageTotals | null>(null);
  /** Last session.usage.updated: active vs standby seconds, priced at different per-minute rates. */
  const liveUsageRef = useRef<{ active_seconds?: number; paused_seconds?: number; seconds?: number } | null>(null);
  const pcRef = useRef<RTCPeerConnection | null>(null);
  const dcRef = useRef<RTCDataChannel | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const silentCtxRef = useRef<AudioContext | null>(null);
  const connectTimerRef = useRef<number | null>(null);
  const audioRef = useRef<HTMLAudioElement>(null);
  const liveIdRef = useRef<string | null>(null);
  /** The current attempt forces media through our TURN relay (iceTransportPolicy "relay"). */
  const relayOnlyRef = useRef(false);
  /** Removes the current mic's mute/ended/devicechange listeners. */
  const micWatchRef = useRef<(() => void) | null>(null);
  const swappingMic = useRef(false);
  /** Headset inputs already tried this call (so a devicechange storm cannot loop). */
  const triedHeadsets = useRef(new Set<string>());
  /** Outbound mute the UI wants (mute button, review, HOLD); re-applied to a swapped mic. */
  const muteWantedRef = useRef(false);
  const wantLive = useRef(false);
  const handledCalls = useRef(new Set<string>());
  const userBuf = useRef<OpenTurn | null>(null);
  const botBuf = useRef<OpenTurn | null>(null);
  const lastBubbleId = useRef("");
  const logRef = useRef<HTMLDivElement>(null);
  const stickToBottom = useRef(true);
  const [unseen, setUnseen] = useState(false);
  const titleId = useId();
  sessionRef.current = session;
  usageRef.current = usage;

  const reviewing = session?.state === "summary_review";
  const question = session?.current_question && session.current_question.question_id !== dismissedQuestion ? session.current_question : null;

  const push = useCallback((role: Bubble["role"], value: string) => {
    const clean = value.trim();
    if (!clean) return;
    const id = `${role}-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
    lastBubbleId.current = id;
    setBubbles((current) => [...current, { id, role, text: clean }]);
  }, []);

  const rememberLive = (key: string, role: "user" | "assistant", delta: string) => {
    const current = sessionRef.current;
    if (history.current && current?.use_existing_data && liveIdRef.current) {
      transcript.add(current.id, liveIdRef.current, history.current.thread_id, key, role, delta);
    }
  };

  /**
   * GPT-Live transcript deltas carry no item id and no "done" event, so turns are
   * split by timing: a pause, or the other speaker taking the floor, starts a new bubble.
   */
  const stream = (buf: typeof userBuf, role: "user" | "assistant", event: RealtimeServerEvent) => {
    const delta = event.delta || "";
    if (!delta) return;
    const now = Date.now();
    const open = buf.current;
    const mine = Boolean(open && lastBubbleId.current === open.id);
    if (!open || !continuesTurn(open, { now, startMs: event.start_ms, lastIsMine: mine })) {
      const id = `${role}-${now}-${Math.random().toString(36).slice(2, 7)}`;
      buf.current = { id, text: delta, lastAt: now, lastEndMs: event.end_ms };
      if (!delta.trim()) { buf.current = null; return; }
      lastBubbleId.current = id;
      rememberLive(id, role, delta);
      setBubbles((current) => [...current, { id, role, text: delta.trimStart() }]);
      return;
    }
    open.text += delta;
    rememberLive(open.id, role, delta);
    open.lastAt = now;
    if (typeof event.end_ms === "number") open.lastEndMs = event.end_ms;
    const { id, text: full } = open;
    setBubbles((current) => current.map((bubble) => (bubble.id === id ? { ...bubble, text: full.trimStart() } : bubble)));
  };

  const closeTurns = (which: "user" | "both" = "both") => {
    userBuf.current = null;
    if (which === "both") botBuf.current = null;
  };

  const setLive = (on: boolean) => {
    onLiveChange?.(on);
  };

  const teardown = useCallback(() => {
    wantLive.current = false;
    // A delegate may never send its final event after the data channel closes.
    setThinking(false);
    closeTurns();
    if (connectTimerRef.current !== null) { window.clearTimeout(connectTimerRef.current); connectTimerRef.current = null; }
    const liveId = liveIdRef.current;
    liveIdRef.current = null;
    if (liveId) {
      sendEvent(dcRef.current, { type: "session.close" });
      const usage = liveUsageRef.current ? { ...liveUsageRef.current } : undefined;
      const end = () => api.coachRealtimeEnd(liveId, usage).catch(() => undefined);
      if (history.current) void withTimeout(transcript.flush(), 2500, "flush_timeout").then(end, end);
      else void end();
      transcript.reset();
    }
    micWatchRef.current?.();
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
    setCallAudioSession(false);
    if (silentCtxRef.current) { void silentCtxRef.current.close().catch(() => undefined); silentCtxRef.current = null; }
    try { dcRef.current?.close(); } catch { /* closed */ }
    dcRef.current = null;
    try { pcRef.current?.close(); } catch { /* closed */ }
    pcRef.current = null;
    if (audioRef.current) { audioRef.current.pause(); audioRef.current.srcObject = null; }
    setLive(false);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const relayTool = async (callId: string | undefined, name: string | undefined, args: string | undefined) => {
    const current = sessionRef.current;
    const liveId = liveIdRef.current;
    if (!callId || handledCalls.current.has(callId)) return;
    handledCalls.current.add(callId);
    if (!current || !liveId || !name) {
      functionOutput(dcRef.current, callId, { ok: false, error: "session_unavailable" }, true);
      return;
    }
    let parsed: unknown = {};
    try { parsed = JSON.parse(args || "{}"); } catch { parsed = {}; }
    try {
      const result = await personalApi.interviewTool(current.id, { live_session_id: liveId, call_id: callId, name, arguments: parsed });
      if (liveIdRef.current !== liveId) return;
      setSession(result.session);
      if (name === "show_choices") { setChoice([]); setDismissedQuestion(null); }
      const draft = (result.output as { draft?: CoachDraft } | null)?.draft;
      if (draft) setHold(draft);
      if (result.session.state === "summary_review") muteOutbound(streamRef.current, true);
      functionOutput(dcRef.current, callId, result.output, true);
    } catch {
      functionOutput(dcRef.current, callId, { ok: false, error: "server_error", message: "Tell the user it did not work and continue." }, true);
    }
  };

  const onEvent = (event: RealtimeServerEvent) => {
    const type = event.type || "";
    if (type === "response.event" && event.event) {
      const inner = event.event as RealtimeServerEvent;
      if (inner.type === "response.output_item.done" && inner.item?.type === "function_call") {
        void relayTool(inner.item.call_id, inner.item.name, inner.item.arguments);
      } else if (inner.type === "response.completed" || inner.type === "response.done") {
        setThinking(false);
        const response = inner.response;
        const current = sessionRef.current;
        const liveId = liveIdRef.current;
        if (response?.usage && response.id && current && liveId) {
          void personalApi.relayUsage(current.id, { live_session_id: liveId, response_id: response.id, model: response.model, usage: response.usage })
            .then((result) => setUsage(result.totals)).catch(() => undefined);
        }
      }
      return;
    }
    if (type === "session.started") {
      if (connectTimerRef.current !== null) { window.clearTimeout(connectTimerRef.current); connectTimerRef.current = null; }
      if (relayOnlyRef.current) rememberRelay(true);
      setLive(true);
      setPhase("live");
      return;
    }
    if (type === "session.usage.updated") {
      const live = (event as { usage?: { active_seconds?: number; paused_seconds?: number; seconds?: number } }).usage;
      if (live) liveUsageRef.current = live;
      return;
    }
    if (type === "session.input_transcript.delta") { stream(userBuf, "user", event); return; }
    if (type === "session.delegation.created") {
      closeTurns("user");
      setThinking(true);
      return;
    }
    if (type === "session.output_transcript.delta" || type === "response.output_audio_transcript.delta") {
      setThinking(false);
      stream(botBuf, "assistant", event);
      return;
    }
    if (type === "session.output_transcript.done" || type === "response.output_audio_transcript.done") {
      botBuf.current = null;
      return;
    }
    if (type === "session.paused") { closeTurns(); return; }
    if (type === "error") {
      setThinking(false);
      const code = event.error?.code || "";
      if (code === "responses_validation_failed") push("system", "تنظیم دستیار روی سرور کامل نیست؛ می‌شود حرف زد ولی ممکن است چیزی ثبت نشود.");
      else push("system", "اتصال زنده با خطا روبه‌رو شد. می‌توانید دوباره وصل شوید.");
      return;
    }
    if (type === "session.ended" || type === "session.closed") {
      teardown();
      setPhase((current) => (current === "live" ? "chat" : current));
    }
  };

  /** Put a fresh mic on the call without hanging up (route change, interrupted capture, headset connected). */
  const swapMic = async (pc: RTCPeerConnection, deviceId?: string) => {
    if (swappingMic.current) return;
    swappingMic.current = true;
    try {
      const next = await acquireMic(8_000, deviceId);
      const track = next.getAudioTracks()[0];
      const sender = pc.getSenders().find((candidate) => candidate.track?.kind === "audio");
      if (pcRef.current !== pc || !wantLive.current || !track || !sender) { next.getTracks().forEach((t) => t.stop()); return; }
      await sender.replaceTrack(track);
      const old = streamRef.current;
      streamRef.current = next;
      if (old && old !== next) old.getTracks().forEach((t) => t.stop());
      muteOutbound(next, muteWantedRef.current);
      setMicAvailable(true);
      watchMic(pc, next);
      const label = micLabel(next);
      push("system", label ? `میکروفون: ${label}` : "میکروفون دوباره وصل شد.");
    } catch {
      if (pcRef.current === pc && wantLive.current) push("system", "میکروفون دوباره وصل نشد؛ «پایان گفتگو» و بعد «گفتگوی صوتی» را بزنید، یا بنویسید.");
    } finally { swappingMic.current = false; }
  };

  /** Follow the call's mic: recover it when iOS interrupts capture, the device disappears, or a headset appears. */
  const watchMic = (pc: RTCPeerConnection, media: MediaStream) => {
    micWatchRef.current?.();
    const track = media.getAudioTracks()[0];
    if (!track) return;
    let muteTimer: number | null = null;
    let changeTimer: number | null = null;
    const current = () => pcRef.current === pc && wantLive.current && streamRef.current === media;
    const onMute = () => {
      if (!current() || muteTimer !== null) return;
      muteTimer = window.setTimeout(() => {
        muteTimer = null;
        if (!current() || !track.muted) return;
        push("system", "صدای میکروفون قطع شد (احتمالاً مسیر صدا یا هدست عوض شد)؛ دوباره وصلش می‌کنم…");
        void swapMic(pc);
      }, MIC_MUTED_RECOVER_MS);
    };
    const onUnmute = () => { if (muteTimer !== null) { window.clearTimeout(muteTimer); muteTimer = null; } };
    const onEnded = () => {
      if (!current()) return;
      push("system", "میکروفون از دست رفت؛ دوباره وصلش می‌کنم…");
      void swapMic(pc);
    };
    const onDeviceChange = () => {
      if (changeTimer !== null) window.clearTimeout(changeTimer);
      changeTimer = window.setTimeout(() => {
        changeTimer = null;
        void (async () => {
          if (!current()) return;
          if (track.readyState === "ended" || track.muted || await inputGone(track)) { if (current()) void swapMic(pc); return; }
          const headset = await headsetInput(media);
          if (headset && current() && !triedHeadsets.current.has(headset.deviceId)) {
            triedHeadsets.current.add(headset.deviceId);
            void swapMic(pc, headset.deviceId);
          }
        })();
      }, 800);
    };
    track.addEventListener("mute", onMute);
    track.addEventListener("unmute", onUnmute);
    track.addEventListener("ended", onEnded);
    navigator.mediaDevices?.addEventListener?.("devicechange", onDeviceChange);
    micWatchRef.current = () => {
      if (muteTimer !== null) window.clearTimeout(muteTimer);
      if (changeTimer !== null) window.clearTimeout(changeTimer);
      track.removeEventListener("mute", onMute);
      track.removeEventListener("unmute", onUnmute);
      track.removeEventListener("ended", onEnded);
      navigator.mediaDevices?.removeEventListener?.("devicechange", onDeviceChange);
      micWatchRef.current = null;
    };
  };

  /**
   * Connect GPT-Live over WebRTC. With our TURN relay available there are two attempts: the first
   * offers direct and relay candidates (or relay only, if that is what worked last time on this
   * device); if no session.started arrives, the second flips to the other mode. A relay-only retry
   * covers networks where ICE checks pass on the direct path but DTLS/media is then dropped.
   */
  const connect = async (current: InterviewSession, relayOnly = prefersRelay(), retried = false) => {
    setEnded("");
    if (typeof RTCPeerConnection === "undefined") {
      setPhase("chat");
      setError("گفتگوی صوتی در این مرورگر در دسترس نیست. می‌توانید بنویسید.");
      return;
    }
    // Never stack calls: a second peer connection would keep the first one's mic open.
    if (pcRef.current || streamRef.current) teardown();
    wantLive.current = true;
    setPhase("connecting");
    setError("");
    handledCalls.current.clear();
    triedHeadsets.current.clear();
    try {
      let media: MediaStream | null = null;
      try {
        setCallAudioSession(true);
        media = typeof navigator.mediaDevices?.getUserMedia === "function" ? await acquireMic() : null;
        // Android often hands us the phone's own mic while a headset is connected: switch to the headset.
        const headset = media ? await headsetInput(media) : null;
        if (headset && media && wantLive.current) {
          triedHeadsets.current.add(headset.deviceId);
          try {
            const better = await acquireMic(8_000, headset.deviceId);
            media.getTracks().forEach((track) => track.stop());
            media = better;
          } catch { /* keep the mic we have */ }
        }
      } catch (reason) {
        const name = (reason as { name?: string })?.name;
        push("system", name === "NotAllowedError" || name === "PermissionDeniedError" ? `${micErrorFa("denied")} می‌توانید بنویسید.` : "میکروفون در دسترس نیست؛ می‌توانید بنویسید.");
      }
      if (!wantLive.current) { media?.getTracks().forEach((track) => track.stop()); return; }
      streamRef.current = media;
      setMicAvailable(Boolean(media));
      const iceServers = await loadIceServers();
      if (!wantLive.current) { teardown(); return; }
      const relay = relayOnly && iceServers.length > 0;
      relayOnlyRef.current = relay;
      const canRetry = iceServers.length > 0 && !retried;
      const retryOtherWay = () => {
        if (relay) rememberRelay(false);
        teardown();
        push("system", relay ? "از راه سرور وصل نشد؛ مستقیم امتحان می‌کنم…" : "مسیر مستقیم جواب نداد؛ از راه سرور خودمان امتحان می‌کنم…");
        void connect(current, !relay, true);
      };
      const pc = new RTCPeerConnection(relay ? { iceServers, iceTransportPolicy: "relay" } : { iceServers });
      pcRef.current = pc;
      // GPT-Live needs input audio to keep running (silence included); without a mic, send silence.
      const silent = media ? null : silentStream();
      if (silent) { streamRef.current = silent.stream; silentCtxRef.current = silent.context; } // stopped/closed on teardown
      const outbound = media || silent?.stream || null;
      // A reconnect starts with a fresh track (enabled): keep the mute the UI shows (button, review, HOLD).
      if (media) muteOutbound(media, muteWantedRef.current);
      if (outbound) outbound.getTracks().forEach((track) => pc.addTrack(track, outbound));
      else pc.addTransceiver("audio", { direction: "recvonly" });
      if (media) {
        watchMic(pc, media);
        const label = micLabel(media);
        if (label) push("system", `میکروفون: ${label}`);
      }
      pc.ontrack = (trackEvent) => {
        const audio = audioRef.current;
        if (!audio) return;
        audio.srcObject = trackEvent.streams[0];
        audio.setAttribute("playsinline", "true");
        void audio.play().catch(() => undefined);
      };
      pc.onconnectionstatechange = () => {
        if (wantLive.current && pcRef.current === pc && pc.connectionState === "failed") {
          // Failed before GPT-Live started: try the other path once.
          if (canRetry && connectTimerRef.current !== null) { retryOtherWay(); return; }
          if (relay) rememberRelay(false);
          teardown();
          setPhase("chat");
          push("system", "اتصال صوتی قطع شد؛ می‌توانید بنویسید یا دوباره وصل شوید.");
        }
      };
      const dc = pc.createDataChannel("oai-events");
      dcRef.current = dc;
      dc.addEventListener("message", (message) => {
        if (dcRef.current !== dc) return;
        try { onEvent(JSON.parse(String(message.data)) as RealtimeServerEvent); } catch { /* not json */ }
      });
      const offer = await pc.createOffer();
      await pc.setLocalDescription(offer);
      await withTimeout(
        iceServers.length ? waitForIce(pc, 6_000, { untilRelay: true }) : waitForIce(pc),
        15_000,
        "آماده‌سازی اتصال زنده زمان‌بر شد.",
      );
      if (!wantLive.current) { teardown(); return; }
      const answer = await withTimeout(
        api.coachRealtime({ sdp: pc.localDescription?.sdp || offer.sdp || "", chip: "create", interview_session_id: current.id }),
        20_000,
        "پاسخ سرور برای اتصال زنده دیر رسید.",
      );
      liveIdRef.current = answer.session_id || null;
      if (!wantLive.current) { teardown(); return; }
      await withTimeout(pc.setRemoteDescription({ type: "answer", sdp: answer.sdp }), 10_000, "اتصال زنده در مرورگر پذیرفته نشد.");
      // The server answered, but audio only flows once the phone reaches OpenAI's media servers.
      // Stay «connecting» until session.started; if it never comes, release the mic and fall back to text.
      connectTimerRef.current = window.setTimeout(() => {
        connectTimerRef.current = null;
        if (!wantLive.current || pcRef.current !== pc) return;
        if (canRetry) { retryOtherWay(); return; }
        if (relay) rememberRelay(false);
        teardown();
        setPhase("chat");
        setError("صدای دستیار به این گوشی نرسید؛ احتمالاً اینترنت یا فیلترشکن تماس صوتی را راه نمی‌دهد. می‌توانید بنویسید یا با فیلترشکن دیگری دوباره وصل شوید.");
      }, canRetry ? LIVE_FIRST_TRY_MS : LIVE_CONNECT_MS);
    } catch (reason) {
      teardown();
      const err = reason as Error & { status?: number };
      // Voice didn't connect: keep the conversation going by text through the same assistant.
      setPhase("chat");
      setError(isAiUnavailable(reason) ? reason.message : err.status === 503 ? "دستیار صوتی روی سرور تنظیم نشده است؛ می‌توانید بنویسید." : `${err.message || "اتصال صوتی برقرار نشد."} می‌توانید بنویسید.`);
    }
  };

  const startAttempt = useRef(0);
  /** Start (or resume) the live interview, then connect. One quiet retry covers a flaky network. */
  const start = async () => {
    const attempt = ++startAttempt.current;
    setPhase("starting");
    setError("");
    for (let tries = 0; tries < 2; tries += 1) {
      try {
        const started = await withTimeout(personalApi.startLiveInterview(trigger, mode), 20_000, "start_timeout");
        if (attempt !== startAttempt.current) return;
        setSession(started);
        history.current = started.history;
        if (started.history?.messages.length) setBubbles(started.history.messages);
        if (started.state === "summary_review") { setPhase("offline"); return; }
        void connect(started);
        return;
      } catch (reason) {
        if (attempt !== startAttempt.current) return;
        const status = (reason as { status?: number })?.status;
        // Network errors and transient server errors (5xx) get one quiet retry.
        if (tries === 0 && (!status || status >= 500)) { await new Promise((resolve) => window.setTimeout(resolve, 600)); continue; }
        setPhase("error");
        setError(startErrorFa(reason));
        return;
      }
    }
  };

  useEffect(() => {
    if (!open) return;
    setBubbles([]);
    setThreads(null);
    setDone(false);
    setEdits({});
    // A draft left waiting (assistant closed or page reloaded before تأیید/رد) blocks new proposals
    // until it expires: bring it back so it can be confirmed or rejected.
    void api.coachSession().then((data) => {
      const pending = data.pending_draft;
      if (pending && RESTORABLE_DRAFT_KINDS.has(pending.kind)) setHold((current) => current ?? pending);
    }).catch(() => undefined);
    void start();
    return () => { startAttempt.current += 1; teardown(); };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  // Follow new text only while the reader is at the bottom; scrolling up to read stays put.
  useEffect(() => {
    const log = logRef.current;
    if (!log) return;
    if (stickToBottom.current) log.scrollTo({ top: log.scrollHeight });
    else setUnseen(true);
  }, [bubbles, thinking, session?.noted?.length]);

  const onLogScroll = () => {
    const log = logRef.current;
    if (!log) return;
    const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 48;
    stickToBottom.current = atBottom;
    if (atBottom) setUnseen(false);
  };

  const jumpToLatest = () => {
    const log = logRef.current;
    stickToBottom.current = true;
    setUnseen(false);
    log?.scrollTo({ top: log.scrollHeight, behavior: "smooth" });
  };
  muteWantedRef.current = micMuted || Boolean(reviewing) || Boolean(hold);
  // Layout effect: the mic is muted in the same commit that shows a HOLD card or the review, never a frame later.
  useLayoutEffect(() => { muteOutbound(streamRef.current, micMuted || Boolean(reviewing) || Boolean(hold)); }, [micMuted, reviewing, hold]);

  // A prompt from elsewhere in the app («با دستیار بشکن») goes in once the call is live.
  useEffect(() => {
    if ((phase === "live" || phase === "chat") && initialPrompt && !promptSent.current) {
      promptSent.current = true;
      sendUserText(initialPrompt);
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [phase, initialPrompt]);

  const tellModel = (text: string) => {
    if (phase === "chat") { void sendChat(text, { silent: true }); return; }
    if (!dcRef.current) return;
    sendEvent(dcRef.current, { type: "response.item.create", item: { type: "message", role: "user", content: [{ type: "input_text", text }] } });
    sendEvent(dcRef.current, { type: "response.create", event_id: `hold-${Date.now()}` });
  };

  const resolveHold = async (accept: boolean) => {
    if (!hold) return;
    setHoldBusy(true);
    setError("");
    const { summary: title } = describeDraft(hold);
    try {
      if (accept) {
        await api.applyDraft(hold.draft_id, hold.proposal, crypto.randomUUID());
        push("system", `ذخیره شد: ${title}`);
        tellModel("پیش‌نویس را تأیید کردم و ذخیره شد.");
        onDone?.();
      } else {
        await api.rejectDraft(hold.draft_id);
        push("system", "پیش‌نویس رد شد؛ چیزی تغییر نکرد.");
        tellModel("پیش‌نویس را رد کردم و بسته شد. چیزی ذخیره نشد.");
      }
      setHold(null);
    } catch (reason) {
      setError(reason instanceof Error && reason.message ? reason.message : "انجام نشد. دوباره امتحان کنید.");
    } finally { setHoldBusy(false); }
  };

  const review = async () => {
    if (!session) return;
    try { setSession(await personalApi.reviewInterview(session.id)); } catch { setError("خلاصه باز نشد. دوباره امتحان کنید."); }
  };

  const endCall = () => { teardown(); setPhase("chat"); setEnded("گفتگوی صوتی تمام شد؛ اگر خواستید بنویسید."); };

  // Hands-free calls keep running with the screen off on Android (ended only if forgotten for 30 min).
  // iOS stops web mic capture in the background, so there the call ends after a short grace.
  // A page that is going away (pagehide) always ends the call so the mic is not left open.
  useEffect(() => {
    if (!open) return;
    const hiddenEndMs = isIOS() ? HIDDEN_END_IOS_MS : HIDDEN_END_MS;
    let hiddenTimer: number | null = null;
    const onVisibility = () => {
      if (document.visibilityState === "hidden") {
        if (hiddenTimer === null && pcRef.current) {
          hiddenTimer = window.setTimeout(() => {
            hiddenTimer = null;
            if (document.visibilityState === "hidden" && pcRef.current) endCall();
          }, hiddenEndMs);
        }
      } else if (hiddenTimer !== null) { window.clearTimeout(hiddenTimer); hiddenTimer = null; }
    };
    const onPageHide = () => { if (pcRef.current || streamRef.current) endCall(); };
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("pagehide", onPageHide);
    return () => {
      if (hiddenTimer !== null) window.clearTimeout(hiddenTimer);
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("pagehide", onPageHide);
    };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  // iOS: voice only works while the screen is on, so keep it awake during the call and say so once.
  useEffect(() => {
    if (phase !== "live" || !isIOS()) return;
    try {
      if (!localStorage.getItem(IOS_SCREEN_HINT_KEY)) {
        localStorage.setItem(IOS_SCREEN_HINT_KEY, "1");
        push("system", "روی آیفون، صدا فقط با صفحهٔ روشن کار می‌کند؛ تا پایان گفتگو صفحه روشن می‌ماند. گوشی را قفل نکنید.");
      }
    } catch { /* storage blocked */ }
    return keepScreenOn();
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [phase]);

  // Call timer: counts while the voice call is live.
  useEffect(() => {
    if (phase !== "live") return;
    setCallSeconds(0);
    const started = Date.now();
    const timer = window.setInterval(() => setCallSeconds(Math.floor((Date.now() - started) / 1000)), 1000);
    return () => window.clearInterval(timer);
  }, [phase]);

  /** Text mode: one HTTP round trip to the delegated model, which may call tools and draft changes. */
  const sendChat = async (clean: string, { silent = false }: { silent?: boolean } = {}) => {
    const current = sessionRef.current;
    if (!current) return;
    if (!silent) { setEnded(""); push("user", clean); stickToBottom.current = true; }
    setThinking(true);
    setError("");
    try {
      const result = history.current
        ? await personalApi.chat(current.id, clean, history.current.thread_id)
        : await personalApi.chat(current.id, clean);
      setSession(result.session);
      push("assistant", result.reply);
      const draft = result.drafts.at(-1);
      if (draft) setHold(draft as CoachDraft);
      if (result.session.current_question?.question_id !== current.current_question?.question_id) { setChoice([]); setDismissedQuestion(null); }
      setUsage((previous) => ({
        input_tokens: (previous?.input_tokens || 0) + result.usage.input_tokens,
        output_tokens: (previous?.output_tokens || 0) + result.usage.output_tokens,
        cost_microusd: (previous?.cost_microusd || 0) + result.usage.cost_microusd,
        responses: (previous?.responses || 0) + 1,
      }));
    } catch (reason) {
      const status = (reason as { status?: number })?.status;
      setError(isAiUnavailable(reason) ? reason.message : status === 503 ? "دستیار روی سرور تنظیم نشده است." : status === 429 ? "سقف استفادهٔ امروز پر شده است." : status === 409 ? "گفتگو تغییر کرده. دستیار را ببندید و دوباره باز کنید." : "پیام نرسید. دوباره بفرستید.");
    } finally {
      setThinking(false);
    }
  };

  const dictationStart = useRef<AbortController | null>(null);
  const cancelDictation = () => {
    dictationStart.current?.abort();
    dictationStart.current = null;
    dictationRef.current?.cancel();
    dictationRef.current = null;
  };

  /** Streaming dictation into the text box (text mode). */
  const toggleDictation = async () => {
    if (dictationRef.current) {
      const session = dictationRef.current;
      dictationRef.current = null;
      const attempt = dictationStart.current;
      const spoken = await session.stop();
      if (dictationStart.current !== attempt) return;
      dictationRef.current = null;
      dictationStart.current = null;
      setDictating(false);
      if (spoken) setText([dictationBase.current, spoken].filter(Boolean).join(" "));
      return;
    }
    if (dictationStart.current) return;
    const controller = new AbortController();
    dictationStart.current = controller;
    dictationBase.current = text.trim();
    try {
      const recording = await startStreamingDictation({
        signal: controller.signal,
        onText: (spoken) => {
          if (!controller.signal.aborted) setText([dictationBase.current, spoken].filter(Boolean).join(" "));
        },
        onFailure: () => {
          if (controller.signal.aborted) return;
          cancelDictation();
          setDictating(false);
          setError("رونویسی قطع شد؛ متن تا همین‌جا ماند.");
        },
      });
      if (controller.signal.aborted) { recording.cancel(); return; }
      dictationRef.current = recording;
      setDictating(true);
    } catch (reason) {
      if (controller.signal.aborted) return;
      dictationStart.current = null;
      setError(isAiUnavailable(reason) ? reason.message : "میکروفون یا رونویسی در دسترس نیست؛ بنویسید.");
    }
  };
  useEffect(() => () => { cancelDictation(); }, []);

  /** Typed text and tapped chips go to the delegated backend as a user message (per the Live guide). */
  const sendUserText = (value: string) => {
    const clean = value.trim();
    if (!clean || (phase === "chat" && thinking)) return;
    if (question) { setChoice([]); setDismissedQuestion(question.question_id); }
    if (dictationStart.current) { cancelDictation(); setDictating(false); }
    if (phase === "chat") { void sendChat(clean); return; }
    if (phase !== "live" || !dcRef.current) { setError("گفتگو وصل نیست. «اتصال دوباره» را بزنید."); return; }
    closeTurns();
    push("user", clean);
    rememberLive(crypto.randomUUID(), "user", clean);
    stickToBottom.current = true;
    sendEvent(dcRef.current, { type: "response.item.create", item: { type: "message", role: "user", content: [{ type: "input_text", text: clean }] } });
    sendEvent(dcRef.current, { type: "response.create", event_id: `typed-${Date.now()}` });
    setThinking(true);
  };

  const submitChoice = () => {
    if (!question) return;
    const labels = question.options.filter((option) => choice.includes(option.key)).map((option) => option.label);
    if (!labels.length) return;
    sendUserText(`انتخاب: ${labels.join("، ")}`);
    setDismissedQuestion(question.question_id);
    setChoice([]);
  };

  const onChoiceChange = (next: string[]) => {
    setChoice(next);
    // Single choice: one tap answers, like tapping a quick reply in a chat.
    if (question?.answer_mode === "single_choice_with_free_text" && next.length === 1) {
      const label = question.options.find((option) => option.key === next[0])?.label;
      if (label) {
        sendUserText(`انتخاب: ${label}`);
        setDismissedQuestion(question.question_id);
        setChoice([]);
      }
    }
  };

  const openThreads = async () => {
    if (!session || !history.current || loadingThreads) return;
    if (threads) { setThreads(null); return; }
    if (phase === "live") endCall();
    setLoadingThreads(true);
    try {
      await transcript.flush();
      setThreads(await personalApi.conversations(session.id));
    } catch { setError("گفتگوها باز نشد. دوباره امتحان کنید."); }
    finally { setLoadingThreads(false); }
  };

  const switchThread = (updated: InterviewSession) => {
    setSession(updated);
    history.current = updated.history;
    setBubbles(updated.history?.messages || []);
    setText("");
    setThreads(null);
    setChoice([]);
    setDismissedQuestion(null);
    setError("");
    setEnded("");
    setPhase("chat");
    stickToBottom.current = true;
    closeTurns();
  };

  const toggleConsent = async () => {
    if (!session) return;
    try {
      const updated = await personalApi.setInterviewConsent(session.id, !session.use_existing_data);
      history.current = updated.history;
      if (!updated.use_existing_data && updated.purpose === "assistant") {
        transcript.reset();
        if (phase === "live") endCall();
        setBubbles([]);
        setThreads(null);
      }
      setSession(updated);
      sendEvent(dcRef.current, {
        type: "session.thinking.append", delegation_id: null,
        content: updated.use_existing_data ? "کاربر اجازه داد از داده‌های فعلی‌اش استفاده شود." : "کاربر اجازهٔ استفاده از داده‌های قبلی را برداشت؛ از آن‌ها استفاده نکن و دوباره نخوان.",
      });
    } catch { setError("تنظیم ذخیره نشد."); }
  };

  const forget = async (cardId: string, title: string) => {
    if (!session) return;
    try {
      setSession(await personalApi.forgetInterviewNote(session.id, cardId));
      sendEvent(dcRef.current, { type: "session.thinking.append", delegation_id: null, content: `کاربر یادداشت «${title}» را حذف کرد؛ آن را نادیده بگیر.` });
    } catch { setError("حذف نشد."); }
  };

  const continueTalking = async () => {
    if (!session) return;
    try {
      const updated = await personalApi.continueInterview(session.id);
      setSession(updated);
      if (phase === "live") {
        sendEvent(dcRef.current, { type: "session.thinking.append", delegation_id: null, content: "کاربر می‌خواهد قبل از ذخیره چیزهای دیگری اضافه کند؛ بپرس چه چیزی." });
      } else void connect(updated);
    } catch { setError("ادامه ممکن نشد."); }
  };

  const save = async () => {
    if (!session?.summary) return;
    setSaving(true);
    setError("");
    try {
      const finalEdits = Object.fromEntries(session.summary.cards.map((card) => [card.card_id, edits[card.card_id] || { value: card.value, accepted: true }]));
      const saved = await personalApi.confirmInterview(session.id, { expected_revision: session.revision, edits: finalEdits });
      setSession(saved);
      setDone(true);
      teardown();
      onDone?.();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "ذخیره نشد. دوباره تلاش کنید.");
    } finally { setSaving(false); }
  };

  if (!open) return null;
  const noted = session?.noted || [];
  const assistantMode = session?.purpose === "assistant";
  const headerTitle = threads ? "گفتگوهای اخیر" : !session || assistantMode ? "دستیار" : "آشنایی با شما";

  return (
    <div className="fixed inset-0 z-50 flex justify-center bg-canvas" role="dialog" aria-modal="true" aria-labelledby={titleId} data-testid="voice-interview">
      <div dir="rtl" className="flex h-dvh w-full max-w-[480px] flex-col overflow-hidden bg-canvas">
        <header className="flex min-h-14 shrink-0 items-center justify-between gap-2 border-b border-border bg-surface px-4 pt-[env(safe-area-inset-top)]">
          <div className="flex min-w-0 items-center gap-2">
            <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-accent text-accent-ink"><Sparkles className="h-4 w-4" /></span>
            <h2 id={titleId} className="truncate text-sm font-bold text-ink">{headerTitle}</h2>
            {phase === "live" && (
              <span className="flex shrink-0 items-center gap-1 rounded-full bg-accent-soft px-2 py-0.5 text-[11px] font-semibold tabular-nums text-accent" aria-label="مدت گفتگو" data-testid="assistant-timer">
                <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-accent" />{fa.format(Math.floor(callSeconds / 60)).padStart(2, "۰")}:{fa.format(callSeconds % 60).padStart(2, "۰")}
              </span>
            )}
          </div>
          <div className="flex shrink-0 items-center gap-1">
            {history.current && !reviewing && !done && !hold && !noted.length && (
              <button type="button" aria-label={threads ? "بازگشت به گفتگو" : "گفتگوهای اخیر"} aria-expanded={Boolean(threads)}
                disabled={loadingThreads || thinking || dictating || (phase !== "live" && phase !== "chat")}
                onClick={() => void openThreads()} className="flex size-11 items-center justify-center rounded-xl text-ink-secondary disabled:opacity-40">
                {loadingThreads ? <LoaderCircle className="size-5 animate-spin" /> : threads ? <ArrowRight className="size-5" /> : <History className="size-5" />}
              </button>
            )}
            <button type="button" onClick={() => { teardown(); onClose(); }} aria-label="بستن" className="flex min-h-10 min-w-10 items-center justify-center rounded-xl text-ink-secondary hover:bg-surface-subtle"><X className="h-5 w-5" /></button>
          </div>
        </header>

        {threads && history.current && session ? (
          <ConversationHistory sessionId={session.id} history={history.current} threads={threads} onSelect={switchThread} />
        ) : <>
        {session && !done && (
          <div className="flex shrink-0 items-center justify-end border-b border-border bg-surface px-3 py-1">
            {history.current && <span className="me-auto text-[11px] text-ink-muted">تاریخچهٔ {faDigits(String(history.current.ttl_hours))} ساعته</span>}
            <button type="button" onClick={() => void toggleConsent()} aria-pressed={!session.use_existing_data} className="relative z-10 min-h-9 touch-manipulation rounded-full px-3 text-xs font-medium text-ink-secondary underline-offset-4 hover:underline active:bg-surface-subtle">
              {session.use_existing_data ? "از داده‌های فعلی‌ام استفاده نکن" : "داده‌های فعلی خوانده نمی‌شود · برگرداندن"}
            </button>
          </div>
        )}

        <div ref={logRef} data-testid="voice-interview-log" onScroll={onLogScroll} className="min-h-0 flex-1 space-y-3 overflow-y-auto px-4 py-3" aria-live="polite">
          {assistantMode && phase === "chat" && !bubbles.length && !hold && !done && !reviewing && (
            <div className="space-y-2 pt-6">
              <p className="mb-3 text-sm font-bold text-ink">از کجا شروع کنیم؟</p>
              {["امروز کدام کار را اول انجام بدهم؟", "برای هدفم چطور نتیجهٔ کلیدی بنویسم؟", "این هفته چه پیشرفتی داشتم؟"].map((prompt) => (
                <button key={prompt} type="button" onClick={() => sendUserText(prompt)}
                  className="block min-h-11 w-full rounded-xl border border-border bg-surface px-3 text-start text-sm text-ink">{prompt}</button>
              ))}
            </div>
          )}
          {phase === "starting" || phase === "connecting" ? (
            <p className="flex items-center justify-center gap-2 pt-10 text-sm text-ink-muted"><LoaderCircle className="h-4 w-4 animate-spin" />{phase === "starting" ? "در حال آماده شدن…" : "در حال وصل شدن؛ چند لحظه بعد سلام می‌کنم…"}</p>
          ) : null}
          {bubbles.map((bubble) => (
            <div key={bubble.id} className={cn(
              "max-w-[85%] rounded-2xl px-3.5 py-2.5 text-sm leading-7 shadow-xs [overflow-wrap:anywhere]",
              bubble.role === "user" ? "me-auto border border-accent/25 bg-accent-soft text-ink" : bubble.role === "assistant" ? "ms-auto border border-border bg-surface text-ink" : "mx-auto max-w-full bg-surface-subtle text-center text-xs text-ink-muted",
            )}>{bubble.text}</div>
          ))}
          {thinking && <p className="ms-auto flex w-fit items-center gap-2 rounded-2xl border border-border bg-surface px-3 py-2 text-xs text-ink-muted"><LoaderCircle className="h-3.5 w-3.5 animate-spin" />در حال بررسی…</p>}
          {unseen && (
            <button type="button" onClick={jumpToLatest} className="sticky bottom-1 z-10 mx-auto flex min-h-9 items-center gap-1 rounded-full border border-border bg-surface px-3 text-xs font-medium text-ink shadow-sm">
              پیام تازه ↓
            </button>
          )}
          {noted.length > 0 && !reviewing && !done && (
            <div className="flex flex-wrap gap-1.5" aria-label="یادداشت‌های این گفتگو">
              {noted.map((note) => (
                <span key={note.card_id} className="flex items-center gap-1 rounded-full border border-border bg-surface px-2.5 py-1 text-[11px] text-ink-secondary">
                  <Check className="h-3 w-3 text-accent" />{note.title}
                  <button type="button" onClick={() => void forget(note.card_id, note.title)} aria-label={`حذف ${note.title}`} className="ms-0.5 rounded-full p-0.5 hover:bg-surface-subtle"><X className="h-3 w-3" /></button>
                </span>
              ))}
            </div>
          )}
          {done && <div className="rounded-2xl border border-success/30 bg-success-soft/40 p-4 text-sm leading-7 text-ink"><Check className="me-2 inline h-5 w-5 text-success" />ذخیره شد. هدف‌ها و کارهای تکراری در سلسله مراتب و امروز دیده می‌شوند. از این به بعد هر وقت دستیار را باز کنید، همین‌ها را می‌داند.</div>}
          {ended && <p className="mx-auto w-fit rounded-full bg-surface-subtle px-3 py-1 text-center text-xs text-ink-muted" data-testid="assistant-ended">{ended}</p>}
        </div>

        {reviewing && session?.summary && !done ? (
          <SummaryReview cards={session.summary.cards} edits={edits} onEdit={setEdits} saving={saving} onSave={() => void save()} onContinue={() => void continueTalking()} />
        ) : !done && (
          <div className="shrink-0 space-y-2 border-t border-border bg-surface px-3 pb-[max(env(safe-area-inset-bottom),0.75rem)] pt-2">
            {!hold && question && (phase === "live" || phase === "chat") && (
              <div className="space-y-1.5" data-testid="voice-interview-choices">
                <p className="px-1 text-[11px] text-ink-muted">{question.text}</p>
                <SelectCarousel
                  key={question.question_id}
                  size="sm"
                  mode={question.answer_mode === "multi_choice_with_free_text" ? "multi" : "single"}
                  label={question.text}
                  options={question.options.map((option) => ({ key: option.key, label: option.label }))}
                  value={choice}
                  onChange={onChoiceChange}
                />
                {question.answer_mode === "multi_choice_with_free_text" && choice.length > 0 && (
                  <button type="button" onClick={submitChoice} className="min-h-10 w-full rounded-xl bg-accent text-xs font-bold text-accent-ink">ارسال {fa.format(choice.length)} انتخاب</button>
                )}
              </div>
            )}
            {hold && (
              <DraftCard draft={hold} busy={holdBusy} onAccept={() => void resolveHold(true)} onReject={() => void resolveHold(false)} />
            )}
            {error && <p role="alert" className="px-1 text-xs text-danger">{error}</p>}
            <form className="flex items-center gap-2" onSubmit={(event) => { event.preventDefault(); if (phase === "chat" && thinking) return; sendUserText(text); setText(""); }}>
              {phase === "chat" ? (
                liveDictationSupported() ? (
                  <button type="button" onClick={() => void toggleDictation()} aria-pressed={dictating} aria-label={dictating ? "پایان دیکته" : "دیکته با صدا"}
                    className={cn("flex h-12 w-12 shrink-0 items-center justify-center rounded-full", dictating ? "bg-danger text-white" : "border border-border text-ink")}>
                    {dictating ? <Square className="h-4 w-4" /> : <Mic className="h-5 w-5" />}
                  </button>
                ) : null
              ) : phase === "live" ? (
                <button type="button" onClick={() => setMicMuted((value) => !value)} disabled={!micAvailable} aria-pressed={micMuted} aria-label={micMuted ? "روشن کردن میکروفون" : "بی‌صدا کردن میکروفون"}
                  className={cn("flex h-12 w-12 shrink-0 items-center justify-center rounded-full", micMuted || !micAvailable ? "border border-danger/40 bg-danger-soft text-danger" : "bg-accent text-accent-ink shadow-md")}>
                  {micMuted || !micAvailable ? <MicOff className="h-5 w-5" /> : <Mic className="h-5 w-5" />}
                </button>
              ) : (
                <button type="button" onClick={() => (session ? void connect(session) : void start())} disabled={phase === "connecting" || phase === "starting"}
                  className="min-h-12 shrink-0 rounded-full bg-accent px-4 text-xs font-bold text-accent-ink disabled:opacity-50">{session ? "اتصال دوباره" : "تلاش دوباره"}</button>
              )}
              <label className="sr-only" htmlFor={`${titleId}-text`}>پیام</label>
              <input id={`${titleId}-text`} value={text} onChange={(event) => setText(event.target.value)} maxLength={1000} enterKeyHint="send" placeholder={phase === "live" ? "بگو یا بنویس…" : phase === "chat" ? (dictating ? "در حال شنیدن…" : "بنویسید یا میکروفون را بزنید…") : "اول وصل شو…"}
                className="min-h-12 min-w-0 flex-1 rounded-full border border-border bg-surface-subtle px-4 text-base text-ink placeholder:text-ink-muted focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent" />
              <button type="submit" disabled={!text.trim() || (phase === "chat" && thinking) || (phase !== "live" && phase !== "chat")} aria-label="ارسال" className="flex h-12 w-12 shrink-0 items-center justify-center rounded-full border border-border text-ink disabled:opacity-40"><Send className="h-5 w-5 rtl:-scale-x-100" /></button>
            </form>
            {noted.length > 0 && (phase === "live" || phase === "chat") && (
              <button type="button" onClick={() => void review()} className="mx-auto block text-[11px] font-semibold text-accent">مرور و ذخیرهٔ {fa.format(noted.length)} مورد</button>
            )}
            {phase === "live" && (
              <button type="button" onClick={endCall} className="flex min-h-12 w-full items-center justify-center gap-2 rounded-2xl bg-danger text-sm font-bold text-white shadow-sm">
                <PhoneOff className="h-5 w-5" aria-hidden />پایان گفتگو
              </button>
            )}
            {phase === "chat" && session && session.state !== "summary_review" && (
              <button type="button" onClick={() => void connect(session)} className="flex min-h-11 w-full items-center justify-center gap-2 rounded-2xl border border-accent/40 text-sm font-semibold text-accent">
                <AudioLines className="h-4 w-4" aria-hidden />گفتگوی صوتی
              </button>
            )}
          </div>
        )}
        {done && (
          <div className="shrink-0 border-t border-border bg-surface p-3">
            <button type="button" onClick={onClose} className="min-h-11 w-full rounded-xl bg-accent text-sm font-bold text-accent-ink">بستن</button>
          </div>
        )}
        </>}
        <audio ref={audioRef} autoPlay playsInline className="hidden" />
      </div>
    </div>
  );
}

function SummaryReview({ cards, edits, onEdit, saving, onSave, onContinue }: {
  cards: SummaryCardRow[];
  edits: Record<string, { value: unknown; accepted: boolean }>;
  onEdit: (next: Record<string, { value: unknown; accepted: boolean }>) => void;
  saving: boolean;
  onSave: () => void;
  onContinue: () => void;
}) {
  const state = (card: SummaryCardRow) => edits[card.card_id] || { value: card.value, accepted: true };
  const accepted = cards.filter((card) => state(card).accepted).length;
  return (
    <section className="max-h-[62dvh] shrink-0 space-y-3 overflow-y-auto border-t-2 border-accent bg-surface px-4 pb-[max(env(safe-area-inset-bottom),0.75rem)] pt-3" aria-label="خلاصهٔ مصاحبه" data-testid="voice-interview-summary">
      <div>
        <h3 className="text-base font-bold text-ink">این‌ها را فهمیدم</h3>
        <p className="text-xs leading-6 text-ink-muted">تا «ذخیره» را نزنی چیزی ثبت نمی‌شود. هر مورد را می‌توانی کنار بگذاری.</p>
      </div>
      {cards.length === 0 && <p className="text-sm text-ink-muted">چیزی برای ذخیره نیست.</p>}
      {cards.map((card) => {
        const current = state(card);
        return (
          <article key={card.card_id} className={cn("space-y-2 rounded-2xl border p-3", current.accepted ? "border-border bg-canvas" : "border-border/60 opacity-60")}>
            <label className="flex items-start gap-3">
              <input type="checkbox" checked={current.accepted} onChange={(event) => onEdit({ ...edits, [card.card_id]: { ...current, accepted: event.target.checked } })} className="mt-1 h-5 w-5 accent-accent" />
              <span className="min-w-0">
                <span className="block text-[11px] font-semibold text-accent">{kindLabel(card.kind)}</span>
                <span className="block font-semibold leading-6 text-ink">{card.title}</span>
              </span>
            </label>
            <CardDetail card={card} />
          </article>
        );
      })}
      <div className="sticky bottom-0 flex gap-2 bg-surface pt-1">
        <button type="button" onClick={onSave} disabled={saving} className="min-h-11 flex-1 rounded-xl bg-accent text-sm font-bold text-accent-ink disabled:opacity-50">
          {saving ? <LoaderCircle className="me-2 inline h-4 w-4 animate-spin" /> : null}ذخیرهٔ {fa.format(accepted)} مورد
        </button>
        <button type="button" onClick={onContinue} disabled={saving} className="min-h-11 rounded-xl border border-border px-3 text-xs font-semibold text-ink">ادامهٔ گفتگو</button>
      </div>
    </section>
  );
}

function kindLabel(kind: string): string {
  return ({ goal_tree: "هدف و نتایج کلیدی", project: "پروژه (بدون نیاز به هدف)", routine: "کار تکراری", context: "نقش یا حوزه", pattern: "الگوی کار", busy_window: "بازهٔ شلوغ", preference: "ترجیح", fact: "دانسته" } as Record<string, string>)[kind] || "مورد";
}

const WEEKDAYS = ["", "شنبه", "یکشنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه"];
const PRIORITY: Record<string, string> = { critical: "بحرانی", high: "زیاد", medium: "متوسط", low: "کم" };

const faDigits = (value: string) => value.replace(/\d/g, (digit) => "۰۱۲۳۴۵۶۷۸۹"[Number(digit)]);
/** "08:00" → "۸:۰۰" (RTL-safe; ranges are written «X تا Y»). */
function faTime(value: unknown): string {
  const match = /^(\d{1,2}):(\d{2})/.exec(String(value ?? ""));
  return match ? faDigits(`${Number(match[1])}:${match[2]}`) : String(value ?? "");
}

function jalali(iso?: string | null) {
  if (!iso) return "";
  try { return new Intl.DateTimeFormat("fa-IR-u-ca-persian", { day: "numeric", month: "long", timeZone: "UTC" }).format(new Date(`${iso}T00:00:00Z`)); } catch { return iso; }
}

function CardDetail({ card }: { card: SummaryCardRow }) {
  const value = (card.value && typeof card.value === "object" ? card.value : {}) as Record<string, unknown>;
  if (card.kind === "goal_tree") {
    const krs = (value.key_results as Array<{ title: string; target: number; unit: string }>) || [];
    const initiatives = (value.initiatives as Array<{ title: string; priority: string; due_on: string | null; key_result_index?: number }>) || [];
    return (
      <div className="space-y-1 text-xs leading-6 text-ink-secondary">
        {(value.start_on || value.end_on) ? <p>{jalali(value.start_on as string)} تا {jalali(value.end_on as string)}</p> : null}
        {krs.map((kr, index) => (
          <div key={index}>
            <p>نتیجهٔ کلیدی: {kr.title} · هدف {fa.format(kr.target)} {kr.unit}</p>
            {initiatives.filter((item) => (item.key_result_index ?? 1) === index + 1).map((item) => (
              <p key={item.title} className="ms-2 border-s border-border ps-2">ابتکار عمل: {item.title} · اولویت {PRIORITY[item.priority] || item.priority}{item.due_on ? ` · سررسید ${jalali(item.due_on)}` : ""}</p>
            ))}
          </div>
        ))}
      </div>
    );
  }
  if (card.kind === "project") {
    const steps = (value.first_steps as string[]) || [];
    return (
      <div className="space-y-1 text-xs leading-6 text-ink-secondary">
        <p>ابتکار عمل · اولویت {PRIORITY[String(value.priority)] || String(value.priority || "")}{value.due_on ? ` · سررسید ${jalali(value.due_on as string)}` : ""}</p>
        {value.done_when ? <p>تمام‌شده یعنی: {String(value.done_when)}</p> : null}
        {steps.length > 0 && <p>قدم‌های اول: {steps.join("، ")}</p>}
      </div>
    );
  }
  if (card.kind === "routine") {
    return <p className="text-xs text-ink-secondary">{value.recurrence === "daily" ? "هر روز" : "هر هفته"}{value.remind_time ? ` · یادآوری ${faTime(value.remind_time)}` : ""}</p>;
  }
  if (card.kind === "busy_window") {
    return <p className="text-xs text-ink-secondary">{WEEKDAYS[Number(value.weekday)] || ""} {faTime(value.start)} تا {faTime(value.end)}</p>;
  }
  if (card.kind === "context") {
    return value.definition ? <p className="text-xs leading-6 text-ink-secondary">{String(value.definition)}</p> : (value.scope_mode === "busy_only" ? <p className="text-xs text-ink-secondary">فقط به‌عنوان زمان پر</p> : null);
  }
  const raw = typeof card.value === "string" || typeof card.value === "number" ? String(card.value)
    : value.start && value.end ? `${faTime(value.start)} تا ${faTime(value.end)}` : value.value != null ? String(value.value) : "";
  const shown = /^\d{1,2}:\d{2}$/.test(raw) ? faTime(raw) : faDigits(raw);
  return shown ? <p className="text-xs text-ink-secondary">{shown}</p> : null;
}
