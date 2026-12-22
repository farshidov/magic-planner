import { Sparkles } from "lucide-react";
import { useEffect, useState } from "react";
import { APP_VERSION, RELEASE_NOTES, SEEN_VERSION_KEY } from "../version";
import { attentionHeld, onAttentionChange } from "../attentionHold";

const VERSION_PATTERN = /^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/;

export interface UpdateSignal {
  forced: boolean;
  releaseVersion: string | null;
}

export function parseUpdateSignal(search: string): UpdateSignal {
  const params = new URLSearchParams(search);
  const releaseVersion = params.get("release_version") || params.get("wg_release_version") || "";
  return {
    forced: params.get("wg_update") === "1",
    releaseVersion: VERSION_PATTERN.test(releaseVersion) ? releaseVersion : null,
  };
}

export function decideUpdateNotice(input: {
  remoteVersion: string | null;
  runningVersion: string;
  seenVersion: string | null;
  signal: UpdateSignal;
}): { open: boolean; stale: boolean; clearSignal: boolean } {
  if (input.remoteVersion && input.remoteVersion !== input.runningVersion) {
    return { open: true, stale: true, clearSignal: false };
  }
  if (input.signal.forced && input.signal.releaseVersion !== input.runningVersion) {
    return { open: true, stale: true, clearSignal: false };
  }
  if (input.signal.forced && input.signal.releaseVersion === input.runningVersion) {
    return { open: false, stale: false, clearSignal: true };
  }
  return { open: input.seenVersion !== input.runningVersion, stale: false, clearSignal: false };
}

function clearUpdateSignal() {
  const url = new URL(window.location.href);
  url.searchParams.delete("wg_update");
  url.searchParams.delete("release_version");
  window.history.replaceState({}, "", `${url.pathname}${url.search}${url.hash}`);
}

function safeSession(): Storage | null {
  try { return window.sessionStorage; } catch { return null; }
}

/** Ask a service worker which release it serves (null when it does not answer). */
export function workerVersion(worker: ServiceWorker | null | undefined, timeoutMs = 2000): Promise<string | null> {
  if (!worker) return Promise.resolve(null);
  return new Promise((resolve) => {
    const channel = new MessageChannel();
    const timer = window.setTimeout(() => resolve(null), timeoutMs);
    channel.port1.onmessage = (event: MessageEvent<{ version?: unknown }>) => {
      window.clearTimeout(timer);
      resolve(typeof event.data?.version === "string" ? event.data.version : null);
    };
    try {
      worker.postMessage({ type: "version" }, [channel.port2]);
    } catch {
      window.clearTimeout(timer);
      resolve(null);
    }
  });
}

/**
 * Bring release `remote` in through the service worker without wiping anything: ask for
 * the new sw.js, let it precache (only changed files download) and take control, and
 * resolve true once this page is controlled by a worker serving `remote`.
 */
export async function activateRelease(
  remote: string,
  sw: ServiceWorkerContainer | undefined = navigator.serviceWorker,
  timeoutMs = 60_000,
): Promise<boolean> {
  if (!sw?.controller) return false;
  if ((await workerVersion(sw.controller)) === remote) return true;
  const registration = await sw.getRegistration().catch(() => undefined);
  if (!registration) return false;
  let switched = false;
  const onSwitch = () => { switched = true; };
  sw.addEventListener("controllerchange", onSwitch);
  try {
    await registration.update().catch(() => undefined);
    const incoming = registration.installing || registration.waiting;
    if (!switched && incoming) {
      await new Promise<void>((resolve) => {
        const timer = window.setTimeout(resolve, timeoutMs);
        const done = () => { window.clearTimeout(timer); resolve(); };
        sw.addEventListener("controllerchange", done, { once: true });
        incoming.addEventListener("statechange", () => { if (incoming.state === "redundant") done(); });
      });
    }
  } finally {
    sw.removeEventListener("controllerchange", onSwitch);
  }
  return (await workerVersion(sw.controller)) === remote;
}

/** Manual escape hatch («بارگذاری نسخهٔ جدید»): drop the worker and every cache, then load from the network. */
async function hardReload() {
  try {
    const regs = await navigator.serviceWorker?.getRegistrations();
    if (regs) await Promise.all(regs.map((r) => r.unregister()));
  } catch {
    /* ignore */
  }
  try {
    const keys = await caches.keys();
    await Promise.all(keys.map((k) => caches.delete(k)));
  } catch {
    /* ignore */
  }
  const url = new URL(window.location.href);
  url.searchParams.set("wg_boot", String(Date.now()));
  window.location.replace(url.toString());
}

const AUTO_RELOAD_KEY = "wg_auto_reload";

/** Reload by itself at most once per remote version (guards against a stale cache loop). */
export function shouldAutoReload(remoteVersion: string, now: number, storage: Pick<Storage, "getItem" | "setItem"> | null): boolean {
  if (!storage) return false;
  try {
    const previous = JSON.parse(storage.getItem(AUTO_RELOAD_KEY) || "null") as { version?: string; at?: number } | null;
    if (previous?.version === remoteVersion && now - (previous.at || 0) < 10 * 60_000) return false;
    storage.setItem(AUTO_RELOAD_KEY, JSON.stringify({ version: remoteVersion, at: now }));
    return true;
  } catch {
    return false;
  }
}

/** Don't yank the page while someone is typing. */
function userIsTyping(): boolean {
  const active = document.activeElement as HTMLInputElement | HTMLTextAreaElement | null;
  return Boolean(active && (active.tagName === "INPUT" || active.tagName === "TEXTAREA") && active.value?.trim());
}

export function UpdateNotice() {
  const [open, setOpen] = useState(false);
  const [stale, setStale] = useState(false);
  const [busy, setBusy] = useState(false);
  // A reminder card or the morning/night sheet is open: stay out of its way.
  const [held, setHeld] = useState(attentionHeld);

  useEffect(() => {
    let cancelled = false;
    let installing = false;
    let deferred = false;
    const signal = parseUpdateSignal(window.location.search);
    const run = async () => {
      // Never reload under a card the user is answering; check again once it closes.
      if (attentionHeld()) {
        deferred = true;
        return;
      }
      let remote: string | null = null;
      try {
        const r = await fetch(`/version.json?t=${Date.now()}`, { cache: "no-store" });
        if (r.ok) {
          const data = (await r.json()) as { version?: string };
          remote = data.version || null;
        }
      } catch {
        /* offline */
      }
      if (cancelled) return;
      let seen: string | null = null;
      try {
        seen = localStorage.getItem(SEEN_VERSION_KEY);
      } catch {
        seen = null;
      }
      const decision = decideUpdateNotice({
        remoteVersion: remote,
        runningVersion: APP_VERSION,
        seenVersion: seen,
        signal,
      });
      if (decision.clearSignal) clearUpdateSignal();
      // A newer version is live: the service worker fetches it in the background (only
      // changed files), then one ordinary reload switches to it. Release notes show after.
      if (decision.stale && remote) {
        if (installing) return;
        installing = true;
        let ready = false;
        try {
          // Without a controlling worker a plain reload already loads from the network.
          ready = navigator.serviceWorker?.controller ? await activateRelease(remote) : true;
        } finally {
          installing = false;
        }
        if (cancelled) return;
        if (attentionHeld()) {
          deferred = true;
          return;
        }
        if (ready && userIsTyping()) return; // the next check (visibility / 15 min) reloads
        if (ready && shouldAutoReload(remote, Date.now(), safeSession())) {
          window.location.reload();
          return;
        }
        // Still stale right after a reload, or a release link the worker could not bring in
        // yet: offer the manual reload. Otherwise keep working; the worker keeps installing.
        if (ready || signal.forced) {
          setStale(true);
          setOpen(true);
        }
        return;
      }
      setStale(decision.stale);
      if (decision.open) setOpen(true);
      else setOpen(false);
    };
    void run();
    const stopWatching = onAttentionChange(() => {
      setHeld(attentionHeld());
      if (!attentionHeld() && deferred) {
        deferred = false;
        void run();
      }
    });
    // Installed apps resume from the background without reloading: check again whenever we come back.
    const onVisible = () => { if (document.visibilityState === "visible") void run(); };
    document.addEventListener("visibilitychange", onVisible);
    const timer = window.setInterval(() => { if (document.visibilityState === "visible") void run(); }, 15 * 60_000);
    return () => {
      cancelled = true;
      stopWatching();
      document.removeEventListener("visibilitychange", onVisible);
      window.clearInterval(timer);
    };
  }, []);

  if (!open || (held && !busy)) return null;

  const ack = async () => {
    if (!stale) {
      // The new bundle is already running (the reload re-registered the service worker): just close.
      try {
        localStorage.setItem(SEEN_VERSION_KEY, APP_VERSION);
      } catch {
        /* private mode */
      }
      setOpen(false);
      return;
    }
    setBusy(true);
    await hardReload();
  };

  return (
    <div role="dialog" aria-modal="true" aria-labelledby="update-notice-title" dir="rtl" className="fixed inset-0 z-[70] bg-black/80 backdrop-blur-sm flex items-end sm:items-center justify-center p-4 pt-[max(1rem,env(safe-area-inset-top))]">
        <div className="bg-surface text-ink rounded-2xl w-full max-w-[480px] overflow-hidden shadow-2xl">
        <div className="p-4 border-b border-border flex items-center gap-2">
          <Sparkles className="w-4 h-4 shrink-0" />
          <h3 id="update-notice-title" className="font-bold">{stale ? "در حال به‌روزرسانی" : `تازه‌های نسخهٔ ${APP_VERSION}`}</h3>
        </div>
        <div className="p-5 space-y-3">
          <p className="text-sm text-ink-muted">
            {stale
              ? busy ? "نسخهٔ تازه در حال نصب است؛ چند لحظه صبر کنید." : "نسخهٔ تازه‌تری آماده است. با دکمهٔ پایین نصب می‌شود."
              : "برنامه به‌روز شد. چیزهای تازه:"}
          </p>
          {!stale && (
            <ul className="space-y-2 text-sm leading-relaxed">
              {RELEASE_NOTES.map((line) => (
                <li key={line} className="flex gap-2">
                  <span className="text-ink-muted shrink-0">•</span>
                  <span>{line}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
        <div className="p-4 bg-surface-subtle">
          <button
            type="button"
            disabled={busy}
            onClick={() => void ack()}
            className="w-full py-3 rounded-xl bg-accent text-accent-ink text-sm font-bold focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus disabled:opacity-50"
          >
            {busy ? "در حال به‌روزرسانی…" : stale ? "بارگذاری نسخهٔ جدید" : "باشه"}
          </button>
        </div>
      </div>
    </div>
  );
}
