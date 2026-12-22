import { useEffect, useRef, useState } from "react";
import { Bell, Calendar, Clock, Mic, MicOff, Plus, X } from "lucide-react";
import { HIERARCHY } from "../copy";
import { cn } from "../lib/utils";
import { api, isAiUnavailable } from "../api";
import { startDictation, toWav } from "../dictation";
import { liveDictationSupported, startStreamingDictation, type StreamingDictation } from "../liveTranscription";
import { faDigits } from "../jalali";
import { TimeSheet } from "./TimePickerSheet";

interface Props {
  coaching?: boolean;
  dueHint?: string | null;
  /** Bumps when the user double-taps or holds a calendar day: focus the box to write a task. */
  focusSignal?: number;
  onClearDue?: () => void;
  relativeTime?: boolean;
  remindTime?: string | null;
  onRemindTimeChange?: (next: string | null) => void;
  onCapture: (title: string) => Promise<"saved" | "queued" | "review" | "failed">;
  isOffline?: boolean;
}


export function CaptureBar({ focusSignal,
  coaching = false,
  dueHint,
  onClearDue,
  relativeTime = true,
  remindTime,
  onRemindTimeChange,
  onCapture,
  isOffline = false,
}: Props) {
  const [title, setTitle] = useState("");
  const submittingRef = useRef(false);
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const [voiceErr, setVoiceErr] = useState("");
  const [showTimeDrawer, setShowTimeDrawer] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const recordingRef = useRef<Awaited<ReturnType<typeof startDictation>> | null>(null);
  const streamingRef = useRef<StreamingDictation | null>(null);
  const streamingStart = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);
  const acquiringRef = useRef(false);
  const baseRef = useRef("");

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      streamingStart.current?.abort();
      recordingRef.current?.cancel();
      streamingRef.current?.cancel();
    };
  }, []);

  useEffect(() => {
    if (focusSignal) inputRef.current?.focus();
  }, [focusSignal]);

  /** Streaming first: words appear in the box while you speak. Falls back to record-then-transcribe. */
  const voice = async () => {
    setVoiceErr("");
    if (streamingRef.current) {
      const session = streamingRef.current;
      streamingRef.current = null;
      setRecording(false);
      setTranscribing(true);
      try {
        const text = await session.stop();
        if (mountedRef.current && text) setTitle(joinText(baseRef.current, text));
      } finally {
        if (mountedRef.current) setTranscribing(false);
      }
      return;
    }
    if (!recordingRef.current && !acquiringRef.current && !transcribing && !isOffline && liveDictationSupported()) {
      acquiringRef.current = true;
      const controller = new AbortController();
      streamingStart.current = controller;
      baseRef.current = title;
      try {
        const session = await startStreamingDictation({
          signal: controller.signal,
          onText: (text) => { if (mountedRef.current) setTitle(joinText(baseRef.current, text)); },
          onFailure: () => {
            streamingRef.current = null;
            if (mountedRef.current) { setRecording(false); setVoiceErr("اتصال رونویسی قطع شد؛ متن تا همین‌جا ماند."); }
          },
        });
        if (!mountedRef.current) { session.cancel(); return; }
        streamingRef.current = session;
        setRecording(true);
        return;
      } catch (reason) {
        if (controller.signal.aborted) return;
        // AI is out of credit: recording would fail the same way. Otherwise fall through to record-then-transcribe.
        if (isAiUnavailable(reason)) { if (mountedRef.current) setVoiceErr(reason.message); return; }
      } finally {
        streamingStart.current = null;
        acquiringRef.current = false;
      }
    }
    if (recordingRef.current) {
      void recordingRef.current.stop();
      return;
    }
    if (acquiringRef.current || transcribing) return;
    if (isOffline) {
      setVoiceErr("دیکته صوتی به اینترنت نیاز دارد؛ متن را بنویسید.");
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      setVoiceErr("ضبط صدا در این مرورگر در دسترس نیست. متن را بنویسید.");
      return;
    }
    try {
      acquiringRef.current = true;
      const session = await startDictation();
      acquiringRef.current = false;
      if (!mountedRef.current) { session.cancel(); void session.result.catch(() => undefined); return; }
      recordingRef.current = session;
      setRecording(true);
      const { audio, duration } = await session.result;
      recordingRef.current = null;
      if (!mountedRef.current) return;
      setRecording(false);
      setTranscribing(true);
      const wav = await toWav(audio);
      if (!mountedRef.current) return;
      const result = await api.transcribeAudio(wav, duration);
      if (mountedRef.current && result.text) setTitle((prev) => (prev ? `${prev} ${result.text}` : result.text));
    } catch (reason) {
      recordingRef.current = null;
      if (mountedRef.current) setVoiceErr(isAiUnavailable(reason) ? reason.message : "ضبط یا تبدیل صدا انجام نشد. دسترسی میکروفون و اینترنت را بررسی کنید.");
    } finally {
      acquiringRef.current = false;
      if (mountedRef.current) { setRecording(false); setTranscribing(false); }
    }
  };

  const joinText = (base: string, text: string) => [base.trim(), text.trim()].filter(Boolean).join(" ");

  const submit = async (raw: string) => {
    const t = raw.trim();
    if (!t || coaching || submittingRef.current) return;
    if (streamingRef.current) { streamingRef.current.cancel(); streamingRef.current = null; setRecording(false); }
    submittingRef.current = true;
    try {
      if (await onCapture(t) !== "failed" && mountedRef.current) {
        setTitle((current) => current === raw ? "" : current);
        setShowTimeDrawer(false);
      }
    } finally { submittingRef.current = false; }
  };

  return (
    <section aria-label="ثبت سریع کار" className="bg-canvas/95 backdrop-blur-md border-t border-border p-3 pb-[max(0.75rem,env(safe-area-inset-bottom))] transition-colors">
      <form
        onSubmit={(e) => {
          e.preventDefault();
          submit(title);
        }}
        className="rounded-2xl border border-border bg-surface p-2 shadow-xs focus-within:border-accent transition-colors"
      >
        <div className="flex items-center gap-1.5">
          <label htmlFor="quick-capture-input" className="sr-only">
            {HIERARCHY.capturePlaceholder || "ثبت کار"}
          </label>
          <input
            ref={inputRef}
            id="quick-capture-input"
            name="title"
            type="text"
            aria-label="تعریف کار"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder={HIERARCHY.capturePlaceholder || "چه کاری در ذهن دارید؟"}
            disabled={coaching}
            autoComplete="off"
            className="flex-1 min-w-0 min-h-[44px] px-2.5 bg-transparent text-ink placeholder:text-ink-muted focus:outline-none text-base"
          />

          {/* Dictation button */}
          <div className="relative shrink-0">
            <button
              type="button"
              onClick={() => void voice()}
              disabled={coaching || transcribing}
              aria-label={recording ? "توقف دیکته صوتی" : "دیکته صوتی"}
              aria-pressed={recording}
              className={cn(
                "min-h-[44px] min-w-[44px] flex items-center justify-center rounded-xl transition-colors shrink-0",
                recording
                  ? "bg-danger text-ink animate-pulse"
                  : "text-ink-secondary hover:bg-surface-subtle hover:text-ink"
              )}
            >
              {recording ? <MicOff className="w-5 h-5" /> : <Mic className="w-5 h-5" />}
            </button>
          </div>

          {/* Optional time toggle */}
          {onRemindTimeChange && (
            <button
              type="button"
              onClick={() => setShowTimeDrawer((v) => !v)}
              aria-label="یادآوری برای کار تازه"
              aria-expanded={showTimeDrawer}
              className={cn(
                "min-h-[44px] min-w-[44px] flex items-center justify-center rounded-xl transition-colors shrink-0",
                remindTime || showTimeDrawer
                  ? "bg-accent-soft text-accent"
                  : "text-ink-secondary hover:bg-surface-subtle hover:text-ink"
              )}
            >
              <Bell className="w-5 h-5" />
            </button>
          )}

          {/* Primary Add button */}
          <button
            type="submit"
            disabled={coaching || !title.trim()}
            onMouseDown={(e) => e.preventDefault()}
            aria-label="افزودن"
            className="min-h-[44px] px-3.5 rounded-xl bg-accent text-accent-ink text-sm font-semibold flex items-center gap-1.5 hover:bg-accent-hover disabled:opacity-40 transition-colors shrink-0 whitespace-nowrap"
          >
            <Plus className="w-4 h-4 stroke-[2.5]" />
            <span className="max-[380px]:hidden">افزودن</span>
          </button>
        </div>

        {/* Context badge strip */}
        {(dueHint || remindTime || isOffline) && (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-2.5 pt-1.5 pb-0.5 text-xs text-ink-secondary border-t border-border/60 mt-1">
            {dueHint && (
              <span className="inline-flex items-center gap-1 text-accent font-medium">
                <Calendar className="w-3.5 h-3.5" />
                روز انتخابی: {dueHint}
                {onClearDue && (
                  <button
                    type="button"
                    onClick={onClearDue}
                    aria-label="برداشتن روز انتخابی"
                    className="mr-1 p-0.5 rounded hover:bg-accent-soft text-ink-muted"
                  >
                    <X className="w-3 h-3" />
                  </button>
                )}
              </span>
            )}
            {remindTime && (
              <span className="inline-flex items-center gap-1">
                <Clock className="w-3.5 h-3.5 text-ink-muted" />
                ساعت یادآوری:{" "}
                <span dir="ltr" className="font-mono tabular-nums font-medium text-ink">
                  {faDigits(remindTime)}
                </span>
              </span>
            )}
            {isOffline && (
              <span className="text-warning font-medium">
                حالت آفلاین: پس از ثبت در صف همگام‌سازی ذخیره می‌شود
              </span>
            )}
          </div>
        )}

      </form>
      {showTimeDrawer && onRemindTimeChange && (
        <TimeSheet open title="ساعت یادآوری کار تازه" context={title.trim() || dueHint || undefined}
          relative={relativeTime && !/فردا|هفته بعد/.test(title)} onClose={() => setShowTimeDrawer(false)}
          clearLabel="حذف یادآوری" value={remindTime ?? null} onChange={onRemindTimeChange} />
      )}
      {voiceErr && (
        <p role="alert" className="text-xs text-danger px-2 mt-1 font-medium">
          {voiceErr}
        </p>
      )}
    </section>
  );
}
