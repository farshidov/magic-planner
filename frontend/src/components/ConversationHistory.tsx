import { useState } from "react";
import { ChevronLeft, MessageSquarePlus } from "lucide-react";
import { formatInstant } from "../timezone";
import { personalApi, type Conversation, type ConversationHistory as History, type ConversationMessage, type InterviewSession } from "../personal";
import { faDigits } from "../jalali";

/** Merge live word deltas into turns. The server already records the HTTP text chat. */
export function liveTranscript() {
  const pending = new Map<string, ConversationMessage>();
  let timer: number | undefined;
  let active = false;
  let saving = Promise.resolve();
  let destination: { id: string; liveId: string; thread: string } | null = null;
  const flush = () => {
    window.clearTimeout(timer);
    const target = destination;
    if (!target || !pending.size) return saving;
    const messages = Array.from(pending.values(), ({ role, text }) => ({
      role, text: text.trim().slice(0, 2000), event_id: crypto.randomUUID(),
    })).filter((row) => row.text);
    pending.clear();
    saving = saving.then(async () => {
      for (let i = 0; i < messages.length; i += 12) {
        const batch = messages.slice(i, i + 12);
        await personalApi.saveTranscript(target.id, target.liveId, target.thread, batch);
      }
    }).catch(() => { /* An interrupted call must still release the microphone and close billing. */ });
    return saving;
  };
  return {
    flush,
    reset() { window.clearTimeout(timer); pending.clear(); destination = null; active = false; },
    add(id: string, liveId: string, thread: string, key: string, role: ConversationMessage["role"], delta: string) {
      if (role === "user") active = true;
      if (!active) return; // opening greetings alone aren't conversations
      destination = { id, liveId, thread };
      pending.set(key, { role, text: (pending.get(key)?.text || "") + delta });
      window.clearTimeout(timer);
      timer = window.setTimeout(flush, 1700);
    },
  };
}

export function ConversationHistory({ sessionId, history, threads, onSelect }: {
  sessionId: string;
  history: History;
  threads: Conversation[];
  onSelect: (session: InterviewSession) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const choose = async (target: string | null) => {
    setBusy(true);
    try {
      onSelect(await personalApi.switchConversation(sessionId, history.thread_id, target));
    } catch {
      setError("گفتگو باز نشد. اگر پیش‌نویسی دارید، اول آن را بررسی کنید.");
    } finally { setBusy(false); }
  };
  return (
    <section className="min-h-0 flex-1 overflow-y-auto p-4" aria-label="گفتگوهای اخیر">
      <button type="button" disabled={busy} onClick={() => void choose(null)} className="flex min-h-12 w-full items-center justify-center gap-2 rounded-xl bg-accent px-3 text-sm font-bold text-accent-ink">
        <MessageSquarePlus className="size-4" />گفتگوی تازه
      </button>
      <p className="mb-3 mt-4 text-xs leading-6 text-ink-muted">متن پیام‌ها تا {faDigits(String(history.ttl_hours))} ساعت می‌ماند. برای ادامه، گفتگو را انتخاب کنید.</p>
      {error && <p role="alert" className="py-2 text-sm text-danger">{error}</p>}
      {!threads.length && <p className="py-6 text-center text-sm text-ink-muted">هنوز گفتگویی ثبت نشده است.</p>}
      {threads.map((row) => (
        <button key={row.id} type="button" disabled={busy} onClick={() => void choose(row.id)}
          className="flex w-full items-center justify-between gap-3 border-b border-border py-3 text-start">
          <span className="min-w-0">
            <span className="line-clamp-2 text-sm font-semibold leading-6 text-ink [overflow-wrap:anywhere]">{row.title}</span>
            <span className="mt-1 block text-xs text-ink-muted">{formatInstant(row.at)}{history.thread_id === row.id ? " · گفتگوی فعلی" : ""}</span>
          </span>
          <ChevronLeft className="size-4 shrink-0 text-ink-muted" />
        </button>
      ))}
    </section>
  );
}
