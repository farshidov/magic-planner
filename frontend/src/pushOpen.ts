/**
 * Getting the app back in step when the user returns to it.
 *
 * 1. Resume: a PWA window left open overnight kept yesterday's Today until a manual reload
 *    (React Query does not refetch on focus here). `shouldRefreshOnResume` decides when to reload.
 * 2. Notification taps: the service worker used to call `client.navigate()`, which on iOS and in
 *    suspended windows often only focused the app, so the tap "did nothing". It now leaves the
 *    target in the meta cache *and* posts it to open windows; the app consumes it once.
 */

/** Same cache and key family the service worker uses (sw.js META_CACHE). */
export const PUSH_META_CACHE = "workgraph-meta";
export const PENDING_OPEN_KEY = "/__workgraph_pending_open";
/** A tap older than this is not acted on: the user has moved on. */
export const PENDING_OPEN_MAX_AGE_MS = 10 * 60_000;
/** Coming back to the app after at least this long reloads the work data. */
export const RESUME_REFRESH_MS = 60_000;

/** The calendar day (YYYY-MM-DD) of `at` in `zone`. */
export function localIsoDate(zone: string, at: Date = new Date()): string {
  try {
    const parts = new Intl.DateTimeFormat("en-CA", { timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(at);
    const get = (type: string) => parts.find((part) => part.type === type)?.value || "";
    return `${get("year")}-${get("month")}-${get("day")}`;
  } catch {
    return at.toISOString().slice(0, 10);
  }
}

/**
 * Reload work data when the app comes back: after RESUME_REFRESH_MS away, or as soon as the
 * account's day has moved past the day the screen shows. The device date is only trusted to
 * move *forward*: a phone whose clock runs slow must not reload every minute.
 */
export function shouldRefreshOnResume(input: {
  lastRefreshAt: number;
  now: number;
  shownDay: string;
  deviceDay: string;
}): boolean {
  const { lastRefreshAt, now, shownDay, deviceDay } = input;
  if (shownDay && deviceDay && deviceDay > shownDay && now - lastRefreshAt > 5_000) return true;
  return now - lastRefreshAt >= RESUME_REFRESH_MS;
}

export interface PendingOpen {
  target: string;
  at: number;
}

/** Only same-origin app paths are accepted, as in sw.js safeTarget. */
export function safeAppTarget(target: unknown): string | null {
  if (typeof target !== "string" || !target.startsWith("/") || target.startsWith("//")) return null;
  try {
    const url = new URL(target, window.location.origin);
    if (url.origin !== window.location.origin) return null;
    return url.pathname + url.search + url.hash;
  } catch {
    return null;
  }
}

export function parsePendingOpen(raw: unknown, now: number = Date.now()): string | null {
  if (!raw || typeof raw !== "object") return null;
  const { target, at } = raw as Partial<PendingOpen>;
  if (typeof at !== "number" || now - at > PENDING_OPEN_MAX_AGE_MS || at - now > 60_000) return null;
  return safeAppTarget(target);
}

/** Read and delete the tap the service worker left behind, if it is still fresh. */
export async function takePendingOpen(): Promise<string | null> {
  if (typeof caches === "undefined") return null;
  try {
    const cache = await caches.open(PUSH_META_CACHE);
    const res = await cache.match(PENDING_OPEN_KEY);
    if (!res) return null;
    await cache.delete(PENDING_OPEN_KEY);
    return parsePendingOpen(await res.json().catch(() => null));
  } catch {
    return null;
  }
}

export async function clearPendingOpen(): Promise<void> {
  if (typeof caches === "undefined") return;
  try {
    const cache = await caches.open(PUSH_META_CACHE);
    await cache.delete(PENDING_OPEN_KEY);
  } catch {
    /* nothing to clear */
  }
}

export type DigestKind = "morning" | "night";

export function digestFromSearch(search: string): DigestKind | null {
  const value = new URLSearchParams(search).get("summary");
  return value === "morning" || value === "night" ? value : null;
}
