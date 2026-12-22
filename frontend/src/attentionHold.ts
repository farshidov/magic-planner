/**
 * The user is answering something the app asked them (a reminder card, the morning/night
 * sheet). While that is on screen, an update must not reload the page or cover it with the
 * "what's new" dialog: a tap on a reminder used to land, the update reloaded the page a
 * second later, and the card was gone.
 *
 * Also keeps the open card across a reload that does happen (a crash, the manual update
 * button), so the tap is never silently lost.
 */

type Listener = () => void;
const holds = new Set<string>();
const listeners = new Set<Listener>();

export function setAttentionHold(key: string, on: boolean): void {
  const had = holds.has(key);
  if (on) holds.add(key);
  else holds.delete(key);
  if (had !== on) listeners.forEach((listener) => listener());
}

export function attentionHeld(): boolean {
  return holds.size > 0;
}

/** Called whenever a hold starts or ends; returns the unsubscribe function. */
export function onAttentionChange(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

const PENDING_KEY = "wg_pending_attention";
/** A card older than this is not brought back after a reload. */
export const PENDING_ATTENTION_MAX_AGE_MS = 10 * 60_000;

export interface PendingAttention {
  reminderToken?: string | null;
  reminderItemId?: string | null;
  digest?: "morning" | "night" | null;
}

function session(): Storage | null {
  try { return window.sessionStorage; } catch { return null; }
}

export function savePendingAttention(value: PendingAttention | null, now: number = Date.now()): void {
  const store = session();
  if (!store) return;
  try {
    if (!value || (!value.reminderToken && !value.digest)) store.removeItem(PENDING_KEY);
    else store.setItem(PENDING_KEY, JSON.stringify({ ...value, at: now }));
  } catch {
    /* private mode or full storage */
  }
}

export function readPendingAttention(now: number = Date.now()): PendingAttention | null {
  const store = session();
  if (!store) return null;
  try {
    const raw = JSON.parse(store.getItem(PENDING_KEY) || "null") as (PendingAttention & { at?: number }) | null;
    if (!raw || typeof raw.at !== "number" || now - raw.at > PENDING_ATTENTION_MAX_AGE_MS || raw.at - now > 60_000) {
      store.removeItem(PENDING_KEY);
      return null;
    }
    const reminderToken = typeof raw.reminderToken === "string" && raw.reminderToken ? raw.reminderToken : null;
    const reminderItemId = typeof raw.reminderItemId === "string" && raw.reminderItemId ? raw.reminderItemId : null;
    const digest = raw.digest === "morning" || raw.digest === "night" ? raw.digest : null;
    if (!reminderToken && !digest) return null;
    return { reminderToken, reminderItemId, digest };
  } catch {
    return null;
  }
}
