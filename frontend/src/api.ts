import { APP_VERSION } from "./version";

const TOKEN_KEY = "wg_access";
const REFRESH_KEY = "wg_refresh";
const REFRESH_RETRY_KEY = "wg_refresh_retry";
const SESSION_KEY = "wg_session";
const COOKIE_MODE_KEY = "wg_auth_cookie_mode";
const OFFLINE_ACCOUNT_KEY = "wg_offline_account_id";
const SIGNED_OUT_KEY = "wg_explicit_signout";

export const SESSION_GENERATION_KEY = "wg_session_generation";
let tabSessionGeneration = localStorage.getItem(SESSION_GENERATION_KEY);

function sessionIsCurrent(generation = tabSessionGeneration) {
  return generation === localStorage.getItem(SESSION_GENERATION_KEY);
}

export function assertSessionCurrent(generation = tabSessionGeneration) {
  if (generation !== tabSessionGeneration || !sessionIsCurrent(generation)) {
    throw apiError({ code: "session_changed", detail: "نشست حساب تغییر کرده است. صفحه را دوباره باز کنید." }, 409);
  }
}

export function sessionGeneration() { return tabSessionGeneration; }

function advanceSession() {
  tabSessionGeneration = crypto.randomUUID();
  localStorage.setItem(SESSION_GENERATION_KEY, tabSessionGeneration);
}

let memoryAccessToken: string | null = null;

const SKIP_REFRESH = [
  "/api/auth/login/",
  "/api/auth/register/",
  "/api/auth/verify/",
  "/api/auth/verify-email/",
  "/api/auth/magic-link/",
  "/api/auth/refresh/",
  "/api/auth/session/mode/",
  "/api/auth/cookie/migrate/",
  "/api/auth/cookie/refresh/",
  "/api/auth/cookie/logout/",
  "/api/auth/password/forgot/",
  "/api/auth/password/reset/",
  "/api/auth/resend-verification/",
];

export type TokenBundle = { access: string; refresh?: string; session_id?: number; cookie_mode?: boolean };

export function cookieSessionEnabled(): boolean {
  return localStorage.getItem(COOKIE_MODE_KEY) === "1";
}

export function getOfflineAccountId(): string | null {
  return cookieSessionEnabled() ? localStorage.getItem(OFFLINE_ACCOUNT_KEY) : null;
}

function rememberOfflineAccount(access: string) {
  const accountId = accessTokenAccountId(access);
  if (accountId) localStorage.setItem(OFFLINE_ACCOUNT_KEY, accountId);
}

function accessTokenAccountId(token: string | null): string | null {
  if (!token) return null;
  try {
    const payload = token.split(".")[1];
    if (!payload) return null;
    const normalized = payload.replace(/-/g, "+").replace(/_/g, "/");
    const decoded = JSON.parse(atob(normalized.padEnd(Math.ceil(normalized.length / 4) * 4, "="))) as { user_id?: unknown; sub?: unknown };
    const id = decoded.user_id ?? decoded.sub;
    return typeof id === "string" || typeof id === "number" ? String(id) : null;
  } catch {
    return null;
  }
}

function csrfToken(): string | null {
  const match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
  return match ? decodeURIComponent(match[1]) : null;
}

async function cookiePost(path: string, body?: unknown, signal?: AbortSignal): Promise<Response> {
  const headers = new Headers({ "Content-Type": "application/json" });
  const csrf = csrfToken();
  if (csrf) headers.set("X-CSRFToken", csrf);
  return fetch(path, {
    method: "POST",
    credentials: "same-origin",
    signal,
    headers,
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
}

export function getToken(): string | null {
  return cookieSessionEnabled() ? memoryAccessToken : localStorage.getItem(TOKEN_KEY);
}

export function getRefresh(): string | null {
  return cookieSessionEnabled() ? null : localStorage.getItem(REFRESH_KEY);
}

export function getSessionId(): number | null {
  const raw = localStorage.getItem(SESSION_KEY);
  return raw ? Number(raw) : null;
}

export function setSession(bundle: TokenBundle | null, preserveGeneration = false) {
  if (!preserveGeneration && (bundle || getToken() || getSessionId())) advanceSession();
  if (!bundle || bundle.cookie_mode || !preserveGeneration) localStorage.removeItem(REFRESH_RETRY_KEY);
  if (!bundle) {
    if (!localStorage.getItem(SESSION_GENERATION_KEY)) tabSessionGeneration = null;
    memoryAccessToken = null;
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(REFRESH_KEY);
    localStorage.removeItem(SESSION_KEY);
    localStorage.removeItem(OFFLINE_ACCOUNT_KEY);
    return;
  }
  localStorage.removeItem(SIGNED_OUT_KEY);
  if (bundle.cookie_mode === true) {
    localStorage.setItem(COOKIE_MODE_KEY, "1");
    memoryAccessToken = bundle.access;
    rememberOfflineAccount(bundle.access);
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(REFRESH_KEY);
  } else if (cookieSessionEnabled()) {
    memoryAccessToken = bundle.access;
    rememberOfflineAccount(bundle.access);
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(REFRESH_KEY);
  } else {
    memoryAccessToken = null;
    localStorage.setItem(TOKEN_KEY, bundle.access);
    if (bundle.refresh) localStorage.setItem(REFRESH_KEY, bundle.refresh);
    else localStorage.removeItem(REFRESH_KEY);
  }
  if (bundle.session_id != null) localStorage.setItem(SESSION_KEY, String(bundle.session_id));
}

export function endLocalSession() {
  assertSessionCurrent();
  localStorage.setItem(SIGNED_OUT_KEY, "1");
  setSession(null);
}

/** The server's OpenAI account is out of credit: the error message is the user-facing explanation. */
export function isAiUnavailable(reason: unknown): reason is Error & { code: "ai_unavailable" } {
  return reason instanceof Error && (reason as { code?: string }).code === "ai_unavailable";
}

/** shown/failed: a notification drawn by the page; server/server_failed: a real push from the server. */
export type PushTestResult = "shown" | "failed" | "server" | "server_failed";

export class AuthError extends Error {
  status = 401;
}

function apiError(data: Record<string, unknown>, status: number) {
  const detail = data.detail;
  const nested =
    data.error && typeof data.error === "object"
      ? (data.error as Record<string, unknown>).message
      : undefined;
  let message = "خطای سرور";
  if (typeof detail === "string") message = detail;
  else if (Array.isArray(detail)) message = String(detail[0]);
  else if (detail && typeof detail === "object") {
    const vals = Object.values(detail as Record<string, unknown>).flat();
    message = String(vals[0] ?? JSON.stringify(detail));
  } else if (typeof nested === "string") message = nested;
  else if (typeof data.message === "string") message = data.message;
  else {
    const vals = Object.values(data).flatMap((v) => (Array.isArray(v) ? v : [v]));
    const first = vals.find((v) => typeof v === "string" && v !== "ok");
    if (typeof first === "string") message = first;
  }
  const err = new Error(message) as Error & { status: number; body: unknown; code?: string };
  err.status = status;
  err.body = data;
  if (typeof data.code === "string") err.code = data.code;
  return err;
}

/**
 * How a token refresh ended. Only "invalid" (the server refused the session, or another
 * account took over the tab) may sign the user out. "unavailable" (no network, timeout,
 * 429/5xx while the API restarts) keeps the session: the call fails and the next one
 * retries. Signing out on a dropped connection used to log people out every half hour on
 * mobile networks, and the sign-out also dropped their reminder subscription.
 */
export type RefreshOutcome = "ok" | "invalid" | "unavailable";

let refreshing: Promise<RefreshOutcome> | null = null;

/** Timeouts, proxy errors and rate limits cannot establish that the session expired. */
export function refreshFailureOutcome(status: number): RefreshOutcome {
  return status === 400 || status === 401 || status === 403 ? "invalid" : "unavailable";
}

async function restoreCookieSession(signal: AbortSignal, restoring: boolean): Promise<RefreshOutcome> {
  const started = tabSessionGeneration;
  const account = accessTokenAccountId(memoryAccessToken) || getOfflineAccountId();
  const sessionId = getSessionId();
  const canAccept = (data?: TokenBundle) => !signal?.aborted && sessionIsCurrent(started)
    && started === tabSessionGeneration
    && (!data || ((!account || accessTokenAccountId(data.access) === account)
      && (!sessionId || !data.session_id || data.session_id === sessionId)));
  const legacyRefresh = localStorage.getItem(REFRESH_KEY);
  if (legacyRefresh) {
    const migrated = await cookiePost("/api/auth/cookie/migrate/", { refresh: legacyRefresh }, signal);
    if (migrated.ok) {
      const data = (await migrated.json()) as TokenBundle;
      if (data.access && canAccept(data)) {
        setSession({ ...data, cookie_mode: true }, true);
        return "ok";
      }
    }
    // Migration can succeed server-side even if its response is lost. Try the
    // rotated HttpOnly cookie before treating the old session as expired.
    if (migrated.status !== 401 && migrated.status !== 403) return refreshFailureOutcome(migrated.status);
  }
  let refreshed = await cookiePost("/api/auth/cookie/refresh/", undefined, signal);
  // A sibling tab may win refresh rotation while this tab still carries the
  // previous cookie on its request. Retry after the winning Set-Cookie lands.
  for (const delay of [120, 280]) {
    if (refreshed.status !== 401) break;
    if (!canAccept()) return "invalid";
    await new Promise((resolve) => window.setTimeout(resolve, delay));
    refreshed = await cookiePost("/api/auth/cookie/refresh/", undefined, signal);
  }
  if (!refreshed.ok) {
    if (refreshed.status === 401 && canAccept() && restoring) setSession(null);
    return refreshFailureOutcome(refreshed.status);
  }
  const data = (await refreshed.json()) as TokenBundle;
  if (!data.access || !canAccept(data)) return "invalid";
  setSession({ ...data, cookie_mode: true }, true);
  return "ok";
}

async function refreshSession(signal?: AbortSignal): Promise<RefreshOutcome> {
  // Boot already has a deadline. An in-app refresh must also settle or all
  // subsequent requests will wait on the same stalled rotation.
  if (signal) return refreshWithSignal(signal, true);
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 12_000);
  try { return await refreshWithSignal(controller.signal, false); }
  finally { clearTimeout(timeout); }
}

async function refreshWithSignal(signal: AbortSignal, restoring: boolean): Promise<RefreshOutcome> {
  const started = tabSessionGeneration;
  const account = accessTokenAccountId(getToken());
  if (!sessionIsCurrent(started)) return "invalid";
  if (refreshing) return refreshing;
  if (cookieSessionEnabled()) {
    // fetch() only throws when the request never got an answer (offline, DNS, reset).
    refreshing = restoreCookieSession(signal, restoring)
      .catch((): RefreshOutcome => "unavailable")
      .finally(() => { refreshing = null; });
    return refreshing;
  }
  const refresh = getRefresh();
  if (!refresh) return "invalid";
  // The installed app and other tabs share a single-use refresh token. Recheck
  // it inside the lock and again before handling a late response on older browsers.
  const sessionId = getSessionId();
  const currentRotation = (): RefreshOutcome | null => {
    if (!sessionIsCurrent(started) || started !== tabSessionGeneration || sessionId !== getSessionId()) return "invalid";
    if (getRefresh() === refresh) return null;
    return getRefresh() && getToken() && account && accessTokenAccountId(getToken()) === account ? "ok" : "invalid";
  };
  const rotate = async (): Promise<RefreshOutcome> => {
    const existing = currentRotation();
    if (existing) return existing;
    // Keep the nonce across a network drop or app restart. Clear it only once
    // the new tokens have been saved or the user changes sessions.
    const retryId = localStorage.getItem(REFRESH_RETRY_KEY) || crypto.randomUUID();
    localStorage.setItem(REFRESH_RETRY_KEY, retryId);
    const res = await fetch("/api/auth/refresh/", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh, retry_id: retryId }),
      signal,
    });
    if (!res.ok) {
      // Only a rejection from the refresh endpoint ends a bearer session.
      // An intermediate gateway can also return e.g. an HTML 403 or 408.
      if (res.status !== 401) return "unavailable";
      const error = await res.json();
      if (!error?.detail && !error?.code) return "unavailable";
      if (!navigator.locks && !currentRotation()) await new Promise((resolve) => setTimeout(resolve, 300));
      return currentRotation() ?? "invalid";
    }
    const data = (await res.json()) as TokenBundle;
    const replaced = currentRotation();
    if (replaced) return replaced;
    if (!data.access || !data.refresh) return "unavailable";
    if ((account && accessTokenAccountId(data.access) !== account)
      || (sessionId && data.session_id && data.session_id !== sessionId)) return "invalid";
    setSession(data, true);
    localStorage.removeItem(REFRESH_RETRY_KEY);
    return "ok";
  };
  const rotation = navigator.locks
    ? navigator.locks.request("wg-refresh", { signal }, rotate)
    : rotate();
  refreshing = rotation.catch((): RefreshOutcome => "unavailable").finally(() => {
    refreshing = null;
  });
  return refreshing;
}

async function refreshAccess(signal?: AbortSignal): Promise<boolean> {
  return (await refreshSession(signal)) === "ok";
}

/** The request could not reach the server; the session is kept and a later call retries. */
export class NetworkError extends Error {
  status = 0;
  code = "network_unavailable";
}

async function checkSessionMode(signal: AbortSignal): Promise<void> {
  if (!navigator.onLine) return;
  try {
    const response = await fetch("/api/auth/session/mode/", { credentials: "same-origin", cache: "no-store", signal });
    if (response.ok) {
      const mode = (await response.json()) as { cookie_mode?: boolean };
      if (!signal.aborted && sessionIsCurrent()) localStorage.setItem(COOKIE_MODE_KEY, mode.cookie_mode ? "1" : "0");
    }
  } catch {
    // Retain the last known mode so an offline PWA can keep its account-scoped cache.
  }
}

export async function restoreSession(): Promise<boolean> {
  const controller = new AbortController();
  const started = tabSessionGeneration;
  let timer: ReturnType<typeof setTimeout>;
  const fallback = () => sessionIsCurrent(started) && started === tabSessionGeneration && Boolean(getToken() || getOfflineAccountId());
  try {
    return await Promise.race([
      restoreSessionWithSignal(controller.signal).catch(fallback),
      new Promise<boolean>((resolve) => {
        timer = setTimeout(() => { controller.abort(); resolve(fallback()); }, 8000);
      }),
    ]);
  } finally { clearTimeout(timer!); }
}

async function restoreSessionWithSignal(signal: AbortSignal): Promise<boolean> {
  if (localStorage.getItem(SIGNED_OUT_KEY)) return false;
  const modeCheck = checkSessionMode(signal);
  // Cookie mode already known: refresh right away and let the mode check finish
  // alongside it, instead of paying one more round trip before any data loads.
  // Unknown or legacy mode still waits, because the answer decides how to restore.
  if (!cookieSessionEnabled()) await modeCheck;
  if (cookieSessionEnabled()) {
    if (!navigator.onLine) return Boolean(getOfflineAccountId());
    if (await refreshAccess(signal)) return true;
    await modeCheck;
    if (cookieSessionEnabled()) return Boolean(getOfflineAccountId());
  }
  if (getToken()) return true;
  const outcome = await refreshSession(signal);
  // Offline or the API restarting at boot: open the cached shell; requests retry the refresh.
  return outcome === "ok" || (outcome === "unavailable" && Boolean(getOfflineAccountId()));
}

const STARTUP_READS = new Set([
  "/api/auth/me/", "/api/workspace/", "/api/today/", "/api/items/",
  "/api/analytics/features/", "/api/reminders/", "/api/personal-context/", "/api/planning/today/",
]);

/** Reads that may legitimately take long to produce or download; they keep the browser's own limits. */
const UNBOUNDED_READS = new Set(["/api/auth/account/export/"]);

/*
 * Connection pools. On some Iranian routes a reused connection stops delivering data
 * after a transfer while a new connection to the same host still works (see the 0.12.9
 * handoff). The browser keeps such a connection open after we abort, so a retry sent the
 * same way hangs on it too. Requests without credentials use a separate connection pool
 * in Chrome and Safari (the reason preconnect needs `crossorigin` for fonts), so a stalled
 * read is retried there. Reads authenticate with the Bearer header and need no cookies.
 * Login and cookie refresh do need cookies and stay on the default pool.
 */
type Pool = "default" | "fresh";
const STALL_MEMORY_MS = 60_000;
let stalledPool: { pool: Pool; at: number } | null = null;

function firstPool(): Pool {
  if (!stalledPool || Date.now() - stalledPool.at > STALL_MEMORY_MS) return "default";
  return stalledPool.pool === "default" ? "fresh" : "default";
}

function poolInit(init: RequestInit, pool: Pool): RequestInit {
  return pool === "fresh" ? { ...init, credentials: "omit" } : init;
}

/** Test hook: forget a remembered stall. */
export function resetConnectionMemory() { stalledPool = null; }

/**
 * Fetches and reads a body under a deadline that also covers the download: a dropped
 * response can have status 200 and still end halfway through its JSON. `waitMs` bounds
 * the time to the response headers; `idleMs` bounds each silent gap in the body, so a
 * slow but moving download is not cut off.
 */
async function fetchJsonWithDeadline(path: string, init: RequestInit, waitMs: number, idleMs: number) {
  const controller = new AbortController();
  let timer = setTimeout(() => controller.abort(), waitMs);
  const progress = () => { clearTimeout(timer); timer = setTimeout(() => controller.abort(), idleMs); };
  try {
    const res = await fetch(path, { ...init, signal: controller.signal, cache: "no-store" });
    progress();
    if (res.status === 204) return { res, data: undefined, parsed: true };
    let text: string | null = null;
    if (res.body && typeof res.body.getReader === "function") {
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      text = "";
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        progress();
        text += decoder.decode(value, { stream: true });
      }
      text += decoder.decode();
    }
    try {
      return { res, data: text === null ? await res.json() : JSON.parse(text), parsed: true };
    } catch (error) {
      if (controller.signal.aborted) throw error;
      return { res, data: undefined, parsed: false };
    }
  } finally { clearTimeout(timer); }
}

type ReadKind = "login" | "startup" | "read";

async function fetchRead(path: string, init: RequestInit, generation: string | null, kind: ReadKind) {
  const route = path.split("?")[0];
  const login = kind === "login";
  let pool: Pool = login ? "default" : firstPool();
  for (let attempt = 0; ; attempt++) {
    assertSessionCurrent(generation);
    try {
      const { res, data, parsed } = await fetchJsonWithDeadline(path, poolInit(init, pool),
        login ? 15_000 : kind === "startup" ? 8_000 : 20_000, login ? 15_000 : 8_000);
      if (!res.ok) return { res, data: parsed && data ? data : {} };
      if (res.status === 204) return { res, data };
      if (!parsed || !data || typeof data !== "object"
        || (login && (typeof data.access !== "string" || !data.access))
        || ((route === "/api/personal-context/" || route === "/api/analytics/features/")
          && (!data.features || typeof data.features !== "object"))
        || (route === "/api/planning/today/" && !data.must_win)
        || (route === "/api/today/" && !Array.isArray(data.items))
        || (route === "/api/items/" && !Array.isArray(data))) {
        throw new NetworkError();
      }
      if (stalledPool?.pool === pool) stalledPool = null;
      return { res, data };
    } catch {
      assertSessionCurrent(generation);
      if (!login) stalledPool = { pool, at: Date.now() };
      // Never replay a password or any other write after an ambiguous failure.
      if (login || attempt || !navigator.onLine) throw new NetworkError(login
        ? "پاسخ ورود نرسید. اتصال اینترنت را بررسی کنید و دوباره روی ورود بزنید."
        : "ارتباط با سرور قطع شد. دوباره تلاش کنید.");
    }
    pool = pool === "default" ? "fresh" : "default";
    await new Promise((resolve) => setTimeout(resolve, 300));
  }
}

/**
 * A public, cookie-free read (no account data) for the login screen. It moves to a
 * separate connection if the first attempt stalls; null when both attempts fail.
 */
export async function publicRead<T>(path: string): Promise<T | null> {
  try {
    const { res, data } = await fetchRead(path, { credentials: "same-origin" }, tabSessionGeneration, "read");
    return res.ok ? (data as T) : null;
  } catch {
    return null;
  }
}

/**
 * Before a password is sent, make sure the connection it will travel on still answers.
 * A login POST sent into a stalled connection never reaches the server, and it must not
 * be replayed automatically. The same request also renews the CSRF cookie.
 */
async function loginConnectionReady(): Promise<boolean> {
  if (!navigator.onLine) return true;
  try {
    // Any complete answer, even an error page, proves the connection delivers data.
    await fetchJsonWithDeadline("/api/auth/session/mode/", { credentials: "same-origin" }, 6_000, 6_000);
    return true;
  } catch {
    return false;
  }
}

export async function request<T>(path: string, init: RequestInit & { _retry?: boolean } = {}, generation = tabSessionGeneration): Promise<T> {
  assertSessionCurrent(generation);
  const headers = new Headers(init.headers);
  if (!headers.has("Content-Type") && !(init.body instanceof FormData)) headers.set("Content-Type", "application/json");
  headers.set("X-App-Version", APP_VERSION);
  const token = getToken();
  if (token && path !== "/api/auth/login/") headers.set("Authorization", `Bearer ${token}`);
  const method = (init.method || "GET").toUpperCase();
  if (cookieSessionEnabled() && !["GET", "HEAD", "OPTIONS", "TRACE"].includes(method)) {
    const csrf = csrfToken();
    if (csrf) headers.set("X-CSRFToken", csrf);
  }
  assertSessionCurrent(generation);
  const options: RequestInit = { ...init, credentials: "same-origin", headers };
  const login = method === "POST" && path === "/api/auth/login/";
  const route = path.split("?")[0];
  const kind: ReadKind | null = init.signal ? null
    : login ? "login"
    : method !== "GET" || UNBOUNDED_READS.has(route) ? null
    : STARTUP_READS.has(route) ? "startup" : "read";
  if (login && !(await loginConnectionReady())) {
    throw new NetworkError("اتصال به سرور گیر کرده بود و رمز فرستاده نشد. چند ثانیه صبر کنید و دوباره روی ورود بزنید.");
  }
  const startup = kind ? await fetchRead(path, options, generation, kind) : null;
  const res = startup ? startup.res : await fetch(path, options);
  assertSessionCurrent(generation);
  if (res.status === 401 && !init._retry && !SKIP_REFRESH.some((p) => path.startsWith(p))) {
    // Other requests may have finished rotation while this 401 was in flight.
    const outcome = getToken() && token !== getToken() ? "ok" : await refreshSession();
    assertSessionCurrent(generation);
    if (outcome === "ok") return request<T>(path, { ...init, _retry: true }, generation);
    if (outcome === "unavailable") throw new NetworkError("اتصال به سرور برقرار نشد. کمی بعد دوباره امتحان کنید.");
    setSession(null);
    throw new AuthError("auth expired");
  }
  if (res.status === 204) return undefined as T;
  const data = (startup ? startup.data : await res.json().catch(() => {
    if (res.ok && method === "GET") throw new NetworkError("اطلاعات کامل دریافت نشد. دوباره تلاش کنید.");
    return {};
  })) as Record<string, unknown>;
  assertSessionCurrent(generation);
  if (!res.ok) throw apiError(data, res.status);
  return data as T;
}

export interface AssistantModelOption { tier: "easy" | "medium" | "hard"; model: string; label: string; enabled?: boolean; input_per_1m?: string | null; output_per_1m?: string | null; cached_per_1m?: string | null }
export interface AssistantPrefs { realtime_voice: string; realtime_thinking: string; assistant_model?: string; voices?: string[]; thinking_levels?: string[]; models?: AssistantModelOption[] }
export interface MyUsageRow { service: string; model: string; calls: number; input_tokens: number; output_tokens: number; cached_input_tokens: number; reasoning_tokens: number; duration_seconds: number; cost_microusd: number }
export interface MyUsage { month_start: string; resets_on: string; currency: string; estimated: boolean; totals: { cost_microusd: number; input_tokens: number; output_tokens: number; live_seconds: number; calls: number }; models: MyUsageRow[] }

export type DeleteMode = "subtree" | "keep_children";
export interface DeleteResult { batch_id: string; deleted: number; kept_children: number }
export interface DeletePreviewRow { id: string; title: string; okr_level: string | null; status: string; depth: number }
export interface DeletePreview {
  item_id: string;
  items: DeletePreviewRow[];
  total: number;
  children_total: number;
  counts: Record<string, number>;
  truncated: boolean;
  keep_days: number;
}
export interface TrashBatch { batch_id: string; title: string; okr_level: string | null; count: number; deleted_at: string; purge_after: string }

export type LiveRoute = "talk" | "mine" | "create" | "edit" | "chore" | "memory";
export interface LiveRouteSelection {
  delegation_id: string;
  selected: LiveRoute;
  routes: { key: LiveRoute; label: string }[];
  reply: string;
}

export interface MeUser {
  id: number;
  email: string;
  phone: string;
  is_staff: boolean;
  email_verified: boolean;
  has_password: boolean;
  pending_email: string;
  quiet_start: string;
  quiet_end: string;
  morning_start: string;
  morning_end: string;
  daily_push_enabled: boolean;
  morning_digest_enabled: boolean;
  morning_digest_time: string;
  night_summary_enabled: boolean;
  night_summary_time: string;
  /** Minutes the «… بعد» button on a reminder notification snoozes for (15/30/60/120). */
  snooze_default_minutes?: number;
  timezone: string;
  workspace_id: string;
  plan: { slug: string; name: string; monthly_request_limit: number | null; monthly_ai_limit: number | null };
  usage_month: { requests: number; ai: number };
}

export interface BillingOverview {
  plan: { slug: string; name: string };
  subscription: {
    status: "trialing" | "active" | "canceled" | "past_due" | "expired";
    trial_started_at: string | null;
    trial_ends_at: string | null;
    current_period_end: string | null;
    cancel_at_period_end: boolean;
    trial_active: boolean;
  };
  trial_offer: { eligible: boolean; reason: string; days: number };
  checkout: {
    monthly_available: boolean;
    annual_available: boolean;
    blocked_by_subscription?: boolean;
    monthly_price_minor: number | null;
    annual_price_minor: number | null;
    currency: string;
  };
  portal_available: boolean;
}

export type FeatureFlagKey =
  | "simplified_shell"
  | "today_primary_focus"
  | "weekly_planning"
  | "focus_blocks"
  | "task_decomposition"
  | "execution_calibration"
  | "jev_semantics"
  | "calendar_sync"
  | "calendar_mirroring"
  | "confirmed_scheduling"
  | "strategy_experiments"
  | "web_push"
  | "scheduled_item_push"
  | "release_push"
  | "contextual_trial"
  | "durable_proposals"
  | "core_onboarding";

export interface OnboardingProposal {
  draft_id: string;
  proposal: Record<string, unknown>;
  decision?: import("./types").DecisionEvidence | null;
  expires_at: string;
}

export interface OnboardingSnapshot {
  enabled: boolean;
  session: {
    id: string;
    status: "in_progress" | "skipped" | "completed";
    step: "focus" | "brain_dump" | "proposal" | "commitment" | "today";
    focus_objective_id: string | null;
    brain_dump: string;
    proposal: OnboardingProposal | null;
    proposal_job: { job_id: string; status: ProposalJobReceipt["status"]; error_code: string | null; correlation_id: string } | null;
    first_must_win_visible_at: string | null;
  } | null;
  objectives: { id: string; title: string; placeholder: boolean }[];
  planning_features: { today_primary_focus?: boolean; weekly_planning?: boolean };
}

export interface PrimaryFocusAssignment {
  id: string;
  objective: { id: string; title: string; status: string; eligible: boolean };
  source: "user" | "review" | "onboarding";
  started_at: string;
  ended_at: string | null;
}

export interface PrimaryFocusSnapshot {
  active: PrimaryFocusAssignment | null;
  history: PrimaryFocusAssignment[];
}

export type ReminderAction = "done" | "dropped" | "snooze";

/** What the reminder quick card shows for a push's action token (`POST /api/push/act/preview/`). */
export interface ReminderPreview {
  kind: "explicit_time" | "due_fallback" | "snooze" | "nudge";
  routine_state?: "paused" | "ended" | "active" | null;
  item_id: string;
  title: string;
  status: import("./types").Status;
  okr_level: string | null;
  due_on: string | null;
  jalali_due: string | null;
  late: boolean;
  remind_time: string | null;
  parent_title: string | null;
  acted_action: ReminderAction | null;
  snooze_choices: { minutes: number; label: string }[];
  snooze_default: number;
}

export interface ReminderActResult {
  ok: boolean;
  action: ReminderAction;
  item_id: string;
  title: string;
  status: import("./types").Status;
  already?: boolean;
  snoozed_until?: string;
}

export interface PushSubscriptionStatus {
  available: boolean;
  server_ready?: boolean;
  vapid_ready?: boolean;
  subscribed: boolean;
  daily_enabled: boolean;
  morning_digest_enabled?: boolean;
  morning_digest_time?: string;
  night_summary_enabled?: boolean;
  night_summary_time?: string;
  device_id: string | null;
  public_key: string | null;
  minimum_attention_gap_minutes: number;
  reason: string | null;
  capabilities?: {
    morning_digest?: boolean;
    night_summary?: boolean;
    daily_digest: boolean;
    scheduled_items: boolean;
    release_updates?: boolean;
    foreground_fallback?: boolean;
  };
  scheduled_item_push?: boolean;
  release_push_enabled?: boolean;
  last_delivery?: {
    delivery_id: string;
    delivery_kind: "morning_digest" | "night_summary" | "item_reminder" | "release_update";
    status: "scheduled" | "sending" | "sent" | "skipped" | "failed" | "unknown";
    local_date: string | null;
    release_version?: string | null;
    planned_for: string | null;
    sent_at: string | null;
    error_code: string | null;
  } | null;
}

export interface NotificationState {
  permission: "granted" | "denied" | "default" | "unsupported";
  web_push_capable: boolean;
  server_ready: boolean;
  device_subscribed: boolean;
  foreground_fallback: boolean;
  morning_digest_enabled: boolean;
  night_summary_enabled: boolean;
  release_update_enabled: boolean;
  last_test_result: PushTestResult | null;
  last_delivery: PushSubscriptionStatus["last_delivery"];
}

export interface NotificationSummaryPreview {
  delivery_kind: "morning_digest" | "night_summary";
  local_date: string;
  meaningful: boolean;
  payload: Record<string, unknown> | null;
}

export interface GoogleCalendarConnectionSnapshot {
  enabled: boolean;
  mirroring_enabled: boolean;
  configured: boolean;
  connection: null | {
    provider: "google";
    status: "connected" | "needs_reauth" | "error" | "disconnected";
    mirror_scope_granted: boolean;
    last_successful_sync_at: string | null;
    last_error_code: string;
    planner_calendar: null | {
      status: "creating" | "creation_unknown" | "ready" | "error";
      mirror_enabled: boolean;
      last_error_code: string;
      last_reconciled_at: string | null;
      open_cases: Array<{
        id: string;
        kind: "simultaneous_edit" | "external_deletion" | "ambiguous_link";
        focus_block_id: string | null;
        task_title: string | null;
        local_start_at: string | null;
        local_end_at: string | null;
        external_start_at: string | null;
        external_end_at: string | null;
        status: "open" | "resolved";
      }>;
    };
    calendars: Array<{
      id: string;
      summary: string;
      time_zone: string;
      selected: boolean;
      active: boolean;
      sync_status: "queued" | "syncing" | "ready" | "error";
      last_successful_sync_at: string | null;
      last_error_code: string;
    }>;
  };
}

export interface PlanningTask {
  id: string;
  title: string;
  okr_level: import("./types").OkrLevel | null;
  status: import("./types").Status;
  due_on: string | null;
  urgency: number | null;
  importance: number | null;
  updated_at: string;
  user_pin_rank: number | null;
}

export interface StrategicCommitment {
  id: string;
  date: string;
  task: PlanningTask;
  primary_focus_assignment_id: string | null;
  status: "planned" | "active" | "completed" | "missed" | "rescheduled" | "cancelled";
  source: "weekly_plan" | "daily_recommendation" | "onboarding";
  rescheduled_from_id: string | null;
  rescheduled_to_id: string | null;
  planned_at: string;
  completed_at: string | null;
}

export interface SchedulingWindow {
  weekday: number;
  start: string;
  end: string;
}

export interface SchedulingPreferences {
  working_windows: SchedulingWindow[];
  protected_windows: SchedulingWindow[];
  minimum_focus_minutes: number;
  weekly_focus_days: number;
}

export interface ScheduleProposalItem {
  task_id: string;
  date: string;
  start: string;
  duration_minutes: number;
  task_revision: string;
  estimated_minutes: number | null;
  commitment_id: string | null;
  reason_codes: string[];
}

export interface ScheduleProposalSnapshot {
  week_start: string;
  week_end: string;
  timezone: string;
  availability: { calendar_count: number; last_synced_at: string };
  preferences: {
    minimum_focus_minutes: number;
    weekly_focus_days: number;
    working_windows: SchedulingWindow[];
  };
  items: ScheduleProposalItem[];
  existing_blocks: Array<{ id: string; task_id: string; title: string; start: string; end: string }>;
  candidate_tasks: Array<{
    id: string;
    title: string;
    updated_at: string;
    due_on: string | null;
    estimated_minutes: number | null;
  }>;
  no_capacity_days: string[];
  status: "ready" | "no_capacity";
  confirmed_items?: Array<{
    commitment_id: string;
    focus_block_id: string;
    task_id: string;
    date: string;
    start: string;
    end: string;
    calendar_sync: "pending" | "synced" | "not_queued";
  }>;
}

export interface ScheduleProposalResponse {
  id: string;
  status: "pending" | "accepted" | "rejected" | "expired";
  expires_at: string;
  proposal: ScheduleProposalSnapshot;
}

export interface ConfirmedScheduleResponse {
  proposal_id: string;
  items: NonNullable<ScheduleProposalSnapshot["confirmed_items"]>;
  created_count: number;
}

export interface PlanningTodaySnapshot {
  date: string;
  policy_version: string;
  primary_focus: {
    id: string;
    objective: { id: string; title: string; eligible: boolean };
    started_at: string;
  } | null;
  must_win: {
    kind: "commitment" | "recommendation" | "empty";
    commitment: StrategicCommitment | null;
    task: PlanningTask | null;
    reason_codes: string[];
    reasons: string[];
  };
  must_do: PlanningTask[];
  must_do_overflow: number;
  must_do_expanded: boolean;
  other: PlanningTask[];
  alternatives?: Array<{ task: PlanningTask; reason_codes: string[]; reasons: string[] }>;
}

export type CheckInResult = "done" | "partly" | "did_not_start";
export interface ExecutionRecord {
  id: string;
  task_id: string;
  commitment_id: string | null;
  focus_block_id?: string | null;
  kind: "checkin" | "correction" | "undo";
  result: CheckInResult | null;
  actual_minutes: number | null;
  estimated_minutes_snapshot: number | null;
  duration_source: "user_reported" | "timer" | "imported" | null;
  friction: string;
  reported_at: string;
  reported_on: string | null;
  expected_revision: string;
  resulting_revision: string;
  previous_status: import("./types").Status;
  previous_commitment_status: string;
  previous_commitment_completed_at: string | null;
  corrects_id: string | null;
  reverses_id: string | null;
  spawned_item_id: string | null;
}

export interface ExecutionHistoryResponse {
  records: ExecutionRecord[];
  offset: number;
  limit: number;
  total: number;
  more: boolean;
  latest_checkin: ExecutionRecord | null;
  commitment_options: Array<{ id: string; date: string; status: string }>;
}

export interface EstimationCalibration {
  task_id: string;
  estimated_minutes: number | null;
  sample_size: number;
  minimum_sample_size: number;
  sufficient_history: boolean;
  median_actual_to_estimate_ratio: number | null;
  suggested_minutes: number | null;
  basis: string;
}

export interface FocusBlock {
  id: string;
  task_id: string;
  task_title: string;
  strategic_commitment_id: string | null;
  scheduled_start: string;
  scheduled_end: string;
  timezone: string;
  status: "planned" | "elapsed_unconfirmed" | "confirmed_worked" | "unscheduled" | "cancelled";
  source: "manual" | "weekly_plan" | "auto_schedule" | "reschedule";
  sync_version: number;
  created_at: string;
  updated_at: string;
}

export interface ExecutionSessionProjection {
  id: string;
  task_id: string;
  focus_block_id: string | null;
  started_at: null;
  ended_at: null;
  reported_at: string;
  actual_minutes: number | null;
  duration_source: "timer" | "user_reported" | "imported" | "unknown";
  completion_state: "done" | "partly";
  friction: string;
  kind: "checkin" | "correction";
  superseded: boolean;
}

export interface WeeklyReviewSnapshot {
  week_start: string;
  week_end: string;
  timezone: string;
  momentum: { completed: number; planned: number; percent: number | null };
  execution: { done: number; partly: number; did_not_start: number; confirmed_minutes: number };
  key_results_updated: number;
  summary: { text: string; source: "computed_facts" };
  continuity: { active_weeks: number; weeks: number };
  pattern: { code: string; text: string } | null;
  execution_outcome_mismatch: {
    detected: boolean;
    completed_linked_commitments: number;
    linked_key_results: number;
    linked_key_results_updated: number;
    statement: string;
    possible_explanations: string[];
  };
  strategy_experiments_enabled: boolean;
  reflection: { useful: boolean; answer: string; prompt: string };
  review: { id: string | null; status: "open" | "completed" | "skipped"; updated_at: string | null };
  next_week: {
    start: string;
    end: string;
    days: Array<{
      date: string;
      commitment: StrategicCommitment | null;
      eligible_tasks: PlanningTask[];
      suggested_task: PlanningTask | null;
      editable: boolean;
    }>;
  };
}

export type WeeklyReviewStatus = "completed" | "skipped";
export type WeeklyReflectionAnswer =
  | "outcome_more_time"
  | "actions_not_effective"
  | "external_blocker"
  | "metric_mismatch"
  | "not_sure"
  | "skip";

export interface StrategyExperiment {
  id: string;
  key_result: { id: string; title: string };
  title: string;
  hypothesis: string;
  success_signal_text: string;
  success_signal_schema: Record<string, unknown> | null;
  lifecycle: "draft" | "active" | "completed" | "abandoned";
  evaluation: "not_evaluated" | "supported" | "not_supported" | "inconclusive";
  started_at: string | null;
  review_at: string;
  ended_at: string | null;
  evidence_summary: string;
  created_at: string;
  updated_at: string;
  actions: Array<{ id: string; work_item: { id: string; title: string }; ordinal: number; role: "action" | "measurement" | "review" }>;
  evaluation_history: Array<{
    id: string;
    sequence: number;
    evaluation: "supported" | "not_supported" | "inconclusive";
    evidence_summary: string;
    evidence_snapshot: Record<string, unknown>;
    evaluated_at: string;
  }>;
}

export interface StrategyExperimentsSnapshot {
  experiments: StrategyExperiment[];
  key_results: Array<{ id: string; title: string; objective_title: string }>;
  candidate_tasks: Array<{ id: string; title: string; key_result_id: string; key_result_title: string }>;
}

export interface DraftReceipt {
  draft_id: string;
  kind: string;
  proposal: Record<string, unknown>;
  decision?: import("./types").DecisionEvidence | null;
  expires_at: string;
  needs_confirm: boolean;
}

export interface ExecutionMutationResponse {
  record: ExecutionRecord;
  task: { id: string; status: import("./types").Status; updated_at: string };
  commitment?: { id: string; status: string; completed_at: string | null } | null;
  spawned_id?: string | null;
  spawned_due_on?: string | null;
  reversed_record_id?: string;
}
export interface CreateCheckInPayload {
  routine_action?: "early" | "finish";
  result: CheckInResult;
  expected_updated_at: string;
  focus_block_id?: string | null;
  actual_minutes?: number | null;
  duration_source?: "user_reported" | null;
  friction?: string;
  corrects_id?: string | null;
  idempotency_key: string;
}

export interface AuthSessionRow {
  id: number;
  user_agent: string;
  ip: string | null;
  created_at: string;
  last_seen_at: string;
  expires_at: string;
  active: boolean;
}

export interface AccountDeletionSnapshot {
  enabled: boolean;
  grace_days: number;
  has_password: boolean;
  request: null | {
    id: string;
    status: "scheduled" | "blocked" | "processing" | "cancelled" | "completed";
    requested_at: string;
    scheduled_for: string;
    blocker_code: string;
    can_cancel: boolean;
  };
}

export interface UsageUser {
  id: number;
  email: string;
  is_staff: boolean;
  is_active: boolean;
  email_verified: boolean;
  date_joined: string;
  last_login: string | null;
  plan: string;
  items: number;
  requests_month: number;
  ai_month: number;
  ai_breakdown_month?: Array<{ user_id: number; provider: string; service: string; model: string; requests: number; input_tokens: number | null; output_tokens: number | null; reasoning_tokens: number | null; cached_input_tokens: number | null; cache_write_tokens: number | null; duration_seconds: string | number | null; call_duration_ms?: number | null; unpriced_requests: number; unconfirmed_requests: number; cost_microusd: number | null; input_tokens_unknown_requests?: number; output_tokens_unknown_requests?: number; reasoning_tokens_unknown_requests?: number; cached_input_tokens_unknown_requests?: number; cache_write_tokens_unknown_requests?: number; duration_seconds_unknown_requests?: number; call_duration_ms_unknown_requests?: number; cost_microusd_unknown_requests?: number }>;
}

export const api = {
  reportNotification: (body: { kind: "permission"; result: "granted" | "denied" | "default" } | { kind: "test"; result: "requested" | "failed" }) =>
    request<{ accepted: boolean }>("/api/decisions/notification-report/", { method: "POST", body: JSON.stringify(body) }),
  features: () => request<{ features: Record<FeatureFlagKey, boolean> }>("/api/analytics/features/"),
  googleCalendarConnection: () => request<GoogleCalendarConnectionSnapshot>("/api/calendar/connection/"),
  startGoogleCalendarConnect: (includeMirroring = false) =>
    request<{ authorization_url: string }>("/api/calendar/google/connect/", {
      method: "POST", body: JSON.stringify({ include_mirroring: includeMirroring }),
    }),
  enableGoogleCalendarMirroring: () =>
    request<{ status: string; message: string }>("/api/calendar/mirror/enable/", { method: "POST", body: "{}" }),
  resolveGoogleCalendarCase: (id: string, choice: "keep_local" | "accept_external" | "link" | "ignore") =>
    request<{ resolved: boolean; case_id: string; resolution: string }>(
      `/api/calendar/mirror/cases/${encodeURIComponent(id)}/resolve/`,
      { method: "POST", body: JSON.stringify({ choice }) },
    ),
  selectGoogleCalendars: (calendar_ids: string[]) =>
    request<{ selected: number; message: string }>("/api/calendar/calendars/select/", {
      method: "POST",
      body: JSON.stringify({ calendar_ids }),
    }),
  refreshGoogleCalendars: () =>
    request<{ calendar_count: number; message: string }>("/api/calendar/calendars/refresh/", { method: "POST", body: "{}" }),
  syncGoogleCalendars: () =>
    request<{ queued: number; message: string }>("/api/calendar/sync/", { method: "POST", body: "{}" }),
  disconnectGoogleCalendar: () =>
    request<{ disconnected: boolean; message?: string }>("/api/calendar/google/disconnect/", { method: "POST", body: "{}" }),
  primaryFocus: () => request<PrimaryFocusSnapshot>("/api/planning/primary-focus/"),
  setPrimaryFocus: (objectiveId: string | null, expectedAssignmentId: string | null, idempotencyKey: string) =>
    request<PrimaryFocusSnapshot>("/api/planning/primary-focus/", {
      method: "POST",
      body: JSON.stringify({
        objective_id: objectiveId,
        expected_assignment_id: expectedAssignmentId,
        idempotency_key: idempotencyKey,
      }),
    }),
  planningToday: (day?: string, options: { alternatives?: boolean; allMustDo?: boolean } = {}) => {
    const params = new URLSearchParams();
    if (day) params.set("date", day);
    if (options.alternatives) params.set("alternatives", "1");
    if (options.allMustDo) params.set("all_must_do", "1");
    const suffix = params.size ? `?${params.toString()}` : "";
    return request<PlanningTodaySnapshot>(`/api/planning/today/${suffix}`);
  },
  commitments: (day?: string) => request<{ commitments: StrategicCommitment[] }>(`/api/planning/commitments/${day ? `?date=${encodeURIComponent(day)}` : ""}`),
  weeklyReview: (weekStart?: string) => request<WeeklyReviewSnapshot>(`/api/planning/weekly-review/${weekStart ? `?week_start=${encodeURIComponent(weekStart)}` : ""}`),
  schedulingPreferences: () => request<{ preferences: SchedulingPreferences; timezone: string }>("/api/planning/schedule/preferences/"),
  saveSchedulingPreferences: (preferences: SchedulingPreferences) => request<{ preferences: SchedulingPreferences; timezone: string }>(
    "/api/planning/schedule/preferences/", { method: "PUT", body: JSON.stringify(preferences) },
  ),
  createScheduleProposal: (week_start: string) => request<ScheduleProposalResponse>(
    "/api/planning/schedule/proposals/", { method: "POST", body: JSON.stringify({ week_start }) },
  ),
  confirmScheduleProposal: (id: string, body: {
    idempotency_key: string;
    items: Array<{ task_id: string; commitment_id?: string | null; date: string; start: string; duration_minutes: number }>;
  }) => request<ConfirmedScheduleResponse>(
    `/api/planning/schedule/proposals/${encodeURIComponent(id)}/confirm/`,
    { method: "POST", body: JSON.stringify(body) },
  ),
  submitWeeklyReview: (body: {
    week_start: string;
    status: WeeklyReviewStatus;
    reflection_answer?: WeeklyReflectionAnswer | "";
    expected_updated_at?: string | null;
    idempotency_key: string;
    selections?: never[];
  }) => request<WeeklyReviewSnapshot>("/api/planning/weekly-review/", { method: "POST", body: JSON.stringify(body) }),
  createWeeklyAdjustmentDraft: (body: {
    week_start: string;
    adjustments: Array<{ date: string; task_id?: string | null; expected_commitment_id?: string | null }>;
    idempotency_key: string;
  }) => request<DraftReceipt>("/api/planning/weekly-adjustments/drafts/", { method: "POST", body: JSON.stringify(body) }),
  proposeWeeklyAdjustment: (body: { week_start: string; instructions: string; idempotency_key: string }) => request<DraftReceipt>("/api/planning/weekly-adjustments/propose/", { method: "POST", body: JSON.stringify(body) }),
  strategyExperiments: () => request<StrategyExperimentsSnapshot>("/api/planning/experiments/"),
  createStrategyExperimentDraft: (body: {
    key_result_id: string; title: string; hypothesis: string; success_signal_text: string;
    review_at: string; actions: Array<{ work_item_id: string; role: "action" | "measurement" | "review" }>;
    idempotency_key: string;
  }) => request<DraftReceipt>("/api/planning/experiments/drafts/", { method: "POST", body: JSON.stringify(body) }),
  createStrategyExperimentUpdateDraft: (id: string, body: {
    title: string; hypothesis: string; success_signal_text: string; review_at: string;
    actions: Array<{ work_item_id: string; role: "action" | "measurement" | "review" }>;
    expected_updated_at: string; idempotency_key: string;
  }) => request<DraftReceipt>(`/api/planning/experiments/${id}/draft/`, { method: "POST", body: JSON.stringify(body) }),
  updateStrategyExperimentLifecycle: (id: string, body: {
    lifecycle: "active" | "completed" | "abandoned"; expected_updated_at: string; idempotency_key: string;
  }) => request<{ experiment: StrategyExperiment }>(`/api/planning/experiments/${id}/lifecycle/`, { method: "POST", body: JSON.stringify(body) }),
  evaluateStrategyExperiment: (id: string, body: {
    evaluation: "supported" | "not_supported" | "inconclusive"; evidence_summary: string;
    expected_updated_at: string; idempotency_key: string;
  }) => request<{ experiment: StrategyExperiment }>(`/api/planning/experiments/${id}/evaluation/`, { method: "POST", body: JSON.stringify(body) }),
  setCommitment: (body: { task_id: string; date: string; expected_commitment_id: string | null; source?: StrategicCommitment["source"]; idempotency_key: string }) =>
    request<{ commitment: StrategicCommitment; changed: boolean }>("/api/planning/commitments/", { method: "POST", body: JSON.stringify(body) }),
  startCommitment: (body: { task_id: string; date: string; expected_commitment_id: string | null; source?: StrategicCommitment["source"]; idempotency_key: string }) =>
    request<{ commitment: StrategicCommitment; started: boolean }>("/api/planning/commitments/start/", { method: "POST", body: JSON.stringify(body) }),
  rescheduleCommitment: (id: string, date: string, idempotency_key: string) =>
    request<{ commitment: StrategicCommitment }>(`/api/planning/commitments/${id}/reschedule/`, { method: "POST", body: JSON.stringify({ date, idempotency_key }) }),
  cancelCommitment: (id: string, idempotency_key: string) =>
    request<{ ok: boolean; commitment: StrategicCommitment }>(`/api/planning/commitments/${id}/cancel/`, { method: "POST", body: JSON.stringify({ idempotency_key }) }),
  executionHistory: (taskId: string, filters: { result?: string; duration_source?: string; has_friction?: string; commitment_id?: string; offset?: number } = {}) => {
    const params = new URLSearchParams({ task_id: taskId, limit: "20" });
    for (const [key, value] of Object.entries(filters)) {
      if (value !== undefined && value !== "all" && value !== "any") params.set(key, String(value));
    }
    return request<ExecutionHistoryResponse>(`/api/execution/checkins/?${params.toString()}`);
  },
  estimationCalibration: (taskId: string) =>
    request<EstimationCalibration>(`/api/execution/calibration/?task_id=${encodeURIComponent(taskId)}`),
  decompositionSuggestion: (taskId: string) =>
    request<DecompositionSuggestion>(`/api/execution/decompositions/suggestion/?task_id=${encodeURIComponent(taskId)}`),
  decompositionThreshold: () => request<{ partly_threshold: number }>("/api/execution/decompositions/settings/"),
  setDecompositionThreshold: (partly_threshold: number) =>
    request<{ partly_threshold: number }>("/api/execution/decompositions/settings/", {
      method: "PUT",
      body: JSON.stringify({ partly_threshold }),
    }),
  proposeDecomposition: (body: { task_id: string; expected_updated_at: string; idempotency_key: string }) =>
    request<ProposalJobStatus>("/api/execution/decompositions/propose/", { method: "POST", body: JSON.stringify(body) }),
  continueDecomposition: (body: { task_id: string; evidence_id: string; expected_updated_at: string }) =>
    request<{ ok: boolean; continued: boolean }>("/api/execution/decompositions/continue/", { method: "POST", body: JSON.stringify(body) }),
  applyDecomposition: (id: string, body: { tasks: string[]; confirm_source_plan_handling: boolean; idempotency_key: string; resolve_decision?: boolean }) =>
    request<DecompositionApplyResult>(`/api/execution/decompositions/${id}/apply/`, { method: "POST", body: JSON.stringify(body) }),
  rejectDecomposition: (id: string) =>
    request<{ ok: boolean; status: "rejected" }>(`/api/execution/decompositions/${id}/reject/`, { method: "POST", body: "{}" }),
  executionSessions: (taskId: string) =>
    request<{ sessions: ExecutionSessionProjection[] }>(`/api/execution/sessions/?task_id=${encodeURIComponent(taskId)}`),
  createCheckIn: (body: CreateCheckInPayload & { task_id: string }) => request<ExecutionMutationResponse>("/api/execution/checkins/", { method: "POST", body: JSON.stringify(body) }),
  focusBlocks: (taskId: string) =>
    request<{ focus_blocks: FocusBlock[] }>(`/api/focus-blocks/?task_id=${encodeURIComponent(taskId)}`),
  createFocusBlock: (body: {
    task_id: string;
    scheduled_start: string;
    scheduled_end: string;
    timezone: string;
    strategic_commitment_id?: string | null;
    idempotency_key: string;
  }) => request<{ focus_block: FocusBlock }>("/api/focus-blocks/", { method: "POST", body: JSON.stringify(body) }),
  cancelFocusBlock: (id: string, idempotency_key: string) =>
    request<{ focus_block: FocusBlock }>(`/api/focus-blocks/${id}/cancel/`, { method: "POST", body: JSON.stringify({ idempotency_key }) }),
  undoCheckIn: (recordId: string, body: { expected_updated_at: string; idempotency_key: string }) =>
    request<ExecutionMutationResponse>(`/api/execution/checkins/${recordId}/undo/`, { method: "POST", body: JSON.stringify(body) }),
  requestMagic: (identifier: string, method: "email" | "phone") =>
    request<{ ok: boolean; message: string; dev_code?: string; dev_token?: string }>(
      "/api/auth/magic-link/",
      { method: "POST", body: JSON.stringify({ identifier, method }) }
    ),
  verify: (identifier: string, code?: string, token?: string) =>
    request<TokenBundle>("/api/auth/verify/", {
      method: "POST",
      body: JSON.stringify({ identifier, code, token }),
    }),
  register: (email: string, password: string, password_confirm: string) =>
    request<{ ok: boolean; message: string; access?: string; refresh?: string; session_id?: number; dev_code?: string }>(
      "/api/auth/register/",
      { method: "POST", body: JSON.stringify({ email, password, password_confirm }) }
    ),
  login: (email: string, password: string) =>
    request<TokenBundle>("/api/auth/login/", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  verifyEmail: (email: string, code?: string, token?: string) =>
    request<TokenBundle>("/api/auth/verify-email/", {
      method: "POST",
      body: JSON.stringify({ email, code, token }),
    }),
  resendVerification: (email: string) =>
    request<{ ok: boolean; message: string; dev_code?: string; already_verified?: boolean }>(
      "/api/auth/resend-verification/",
      { method: "POST", body: JSON.stringify({ email }) }
    ),
  forgotPassword: (email: string) =>
    request<{ ok: boolean; message: string; dev_code?: string; dev_token?: string }>(
      "/api/auth/password/forgot/",
      { method: "POST", body: JSON.stringify({ email }) }
    ),
  resetPassword: (body: { email: string; code?: string; token?: string; password: string; password_confirm: string }) =>
    request<TokenBundle>("/api/auth/password/reset/", { method: "POST", body: JSON.stringify(body) }),
  changePassword: (body: { current_password?: string; password: string; password_confirm: string }) =>
    request<TokenBundle>("/api/auth/password/change/", { method: "POST", body: JSON.stringify(body) }),
  changeEmail: (email: string, password: string) =>
    request<{ ok: boolean; message: string; dev_code?: string; dev_token?: string }>("/api/auth/email/change/", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  confirmEmail: (email: string, code?: string, token?: string) =>
    request<MeUser>("/api/auth/email/confirm/", {
      method: "POST",
      body: JSON.stringify({ email, code, token }),
    }),
  refresh: (refresh: string) =>
    request<TokenBundle>("/api/auth/refresh/", { method: "POST", body: JSON.stringify({ refresh }) }),
  logout: (mode: "this" | "all" = "this") =>
    request<{ ok: boolean }>(cookieSessionEnabled() ? "/api/auth/cookie/logout/" : "/api/auth/logout/", {
      method: "POST",
      body: JSON.stringify(cookieSessionEnabled()
        ? (mode === "all" ? { all: true } : {})
        : (mode === "all" ? { all: true } : { refresh: getRefresh() || "" })),
    }),
  sessions: () => request<{ sessions: AuthSessionRow[] }>("/api/auth/sessions/"),
  revokeSession: (id: number) =>
    request<{ ok: boolean }>(`/api/auth/sessions/${id}/revoke/`, { method: "POST", body: "{}" }),
  me: () => request<MeUser>("/api/auth/me/"),
  billingOverview: () => request<BillingOverview>("/api/billing/"),
  startProTrial: () => request<{ ok: boolean; already_started: boolean; trial_started_at: string; trial_ends_at: string }>("/api/billing/trial/start/", { method: "POST", body: "{}" }),
  billingCheckout: (interval: "monthly" | "annual", idempotency_key: string) =>
    request<{ url: string; kind: "checkout" | "portal" }>("/api/billing/checkout/", { method: "POST", body: JSON.stringify({ interval, idempotency_key }) }),
  billingPortal: () => request<{ url: string }>("/api/billing/portal/", { method: "POST", body: "{}" }),
  patchMe: (body: Record<string, string | boolean | number>) =>
    request<MeUser>("/api/auth/me/", { method: "PATCH", body: JSON.stringify(body) }),
  pushSubscriptionStatus: (deviceId: string) =>
    request<PushSubscriptionStatus>(`/api/push/subscription/?device_id=${encodeURIComponent(deviceId)}`),
  registerPushSubscription: (subscription: import("./permissions").PushSubscriptionPayload) =>
    request<{ subscribed: boolean; daily_enabled: boolean; device_id: string }>("/api/push/subscription/", {
      method: "POST",
      body: JSON.stringify(subscription),
    }),
  /** One real push through Google/Apple to this device (`POST /api/push/test/`). */
  pushTest: (deviceId: string) =>
    request<{ accepted: boolean; code?: string; detail?: string }>("/api/push/test/", {
      method: "POST",
      body: JSON.stringify({ device_id: deviceId }),
    }),
  revokePushSubscription: (deviceId: string) =>
    request<void>("/api/push/subscription/", {
      method: "DELETE",
      body: JSON.stringify({ device_id: deviceId }),
    }),
  notificationSummary: (kind: "morning_digest" | "night_summary", date?: string) =>
    request<NotificationSummaryPreview>(`/api/notifications/summary/?kind=${encodeURIComponent(kind)}${date ? `&date=${encodeURIComponent(date)}` : ""}`),
  reminderPreview: (token: string) =>
    request<ReminderPreview>("/api/push/act/preview/", { method: "POST", body: JSON.stringify({ token }) }),
  reminderAct: (token: string, action: ReminderAction, minutes?: number) =>
    request<ReminderActResult>("/api/push/act/", { method: "POST", body: JSON.stringify({ token, action, minutes }) }),
  pushEvent: (body: {
    event: "click";
    delivery_id: string;
    delivery_kind: "morning_digest" | "night_summary" | "item_reminder" | "release_update";
    local_date?: string;
    release_version?: string;
  }) =>
    request<{ accepted: boolean }>("/api/push/events/", { method: "POST", body: JSON.stringify(body) }),
  adminUsage: () =>
    request<{
      users: UsageUser[];
      month_start: string;
      plans: { slug: string; name: string; is_active: boolean }[];
      /** Set while OpenAI refuses for lack of credit (seen in the last 15 min). */
      ai_quota?: { at: string; source: string } | null;
    }>("/api/auth/admin/usage/"),
  adminPatchUser: (id: number, body: Record<string, unknown>) =>
    request<{ ok: boolean }>(`/api/auth/admin/users/${id}/`, { method: "PATCH", body: JSON.stringify(body) }),
  accountExport: () => request<Record<string, unknown>>("/api/auth/account/export/"),
  accountDeletion: () => request<AccountDeletionSnapshot>("/api/auth/account/deletion/"),
  requestAccountDeletion: (password: string, confirmation: string) =>
    request<{ request: NonNullable<AccountDeletionSnapshot["request"]> }>("/api/auth/account/deletion/", {
      method: "POST", body: JSON.stringify({ password, confirmation }),
    }),
  cancelAccountDeletion: () => request<{ request: NonNullable<AccountDeletionSnapshot["request"]> }>("/api/auth/account/deletion/", { method: "DELETE" }),
  workspace: () =>
    request<{ id: string; installed_packs: string[]; focus_id: string | null }>("/api/workspace/"),
  packs: (packs: string[]) =>
    request<{ installed: string[] }>("/api/packs/", {
      method: "POST",
      body: JSON.stringify({ packs }),
    }),
  getPacks: () => request<{ installed: string[]; focus_id: string | null }>("/api/packs/"),
  items: (focusId?: string | null) => {
    const q = focusId ? `?descendant_of=${focusId}` : "";
    return request<import("./types").WorkItem[]>(`/api/items/${q}`);
  },
  createItem: (body: Record<string, unknown>) =>
    request<import("./types").WorkItem>("/api/items/", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  patchItem: (id: string, body: Record<string, unknown>) =>
    request<import("./types").WorkItem>(`/api/items/${id}/`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  deleteItem: (id: string, mode: DeleteMode = "subtree") =>
    request<DeleteResult>(`/api/items/${id}/?mode=${mode}`, { method: "DELETE" }),
  deletePreview: (id: string) => request<DeletePreview>(`/api/items/${id}/delete-preview/`),
  trash: () => request<{ batches: TrashBatch[]; keep_days: number }>("/api/trash/"),
  restoreTrash: (batchId: string) =>
    request<{ restored: number; detached: number }>(`/api/trash/${batchId}/restore/`, { method: "POST" }),
  setCurrent: (id: string, payload: { metric_current?: number; transcript?: string }) =>
    request<import("./types").WorkItem>(`/api/items/${id}/current/`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  today: (focusId?: string | null) => {
    const q = focusId ? `?descendant_of=${focusId}` : "";
    return request<{
      items: import("./types").WorkItem[];
      empty_copy: string;
      cta_tree: string;
      cta_inbox: string;
      jalali_today: string;
      today: string;
      summary?: import("./types").TodaySummary;
    }>(`/api/today/${q}`);
  },
  capture: (body: {
    title?: string;
    transcript?: string;
    focus_id?: string | null;
    due_on?: string | null;
    planned_on?: string | null;
    remind_time?: string | null;
    idempotency_key?: string;
  }) =>
    request<import("./types").DraftProposal>("/api/capture/", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  transcribeAudio: (audio: Blob, duration: number) => {
    const body = new FormData();
    body.append("audio", audio, "recording.wav");
    body.append("duration_seconds", String(duration));
    return request<{ text: string }>("/api/audio/transcribe/", { method: "POST", body });
  },
  liveTranscriptionStatus: () => request<{ enabled: boolean }>("/api/audio/live/status/"),
  liveTranscriptionStart: () => request<{ session_id: string; token: string; expires_at: number; model: string }>("/api/audio/live/", { method: "POST", body: "{}" }),
  liveTranscriptionEnd: (session_id: string) => request<{ ok: boolean }>("/api/audio/live/end/", { method: "POST", body: JSON.stringify({ session_id }) }),
  coach: (body: Record<string, unknown>) =>
    request<import("./types").DraftProposal>("/api/coach/", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  applyDraft: (id: string, accepted?: Record<string, unknown>, idempotency_key?: string, resolveDecision = false) =>
    request(`/api/drafts/${id}/apply/`, {
      method: "POST",
      body: JSON.stringify({ accepted, idempotency_key, ...(resolveDecision ? { resolve_decision: true } : {}) }),
    }),
  goalSuggestion: (itemId: string, method: "GET" | "POST" = "GET") =>
    request<import("./types").GoalSuggestionReceipt>(`/api/items/${itemId}/goal-suggestion/`, {
      method,
      ...(method === "POST" ? { body: JSON.stringify({}) } : {}),
    }),
  goalBreakdown: (itemId: string, idempotency_key?: string) =>
    request<import("./types").DraftProposal>(`/api/goal-breakdown/${itemId}/`, {
      method: "POST",
      body: JSON.stringify({ idempotency_key }),
    }),
  focus: (focus_id: string | null) =>
    request("/api/focus/", { method: "POST", body: JSON.stringify({ focus_id }) }),
  reminders: (deviceId?: string) =>
    request<{
      reminders: import("./types").Reminder[];
      jalali_today: string;
      delivery_capabilities?: { device_id: string | null; scheduled_items: boolean; morning_digest?: boolean; night_summary?: boolean };
    }>(`/api/reminders/${deviceId ? `?device_id=${encodeURIComponent(deviceId)}` : ""}`),
  calendar: (year?: number, month?: number) => {
    const q = year && month ? `?year=${year}&month=${month}` : "";
    return request<{
      year: number;
      month: number;
      today: string;
      cells: Array<{
        jalali: string;
        gregorian: string;
        day: number;
        items: import("./types").WorkItem[];
        count: number;
        open_count: number;
        done_count: number;
        done_items?: import("./types").WorkItem[];
        stats?: import("./types").DayStats;
      } | null>;
    }>(`/api/calendar/${q}`);
  },
  stats: () =>
    request<{
      today: string;
      zone: string;
      days: Record<string, import("./types").DayStats>;
      routines: import("./types").RoutineStrip[];
      week: import("./types").WeekStats;
    }>("/api/stats/"),
  catalog: () => request<Record<string, unknown>>("/api/catalog/"),
  coachSession: () =>
    request<{
      prefs: { realtime_voice: string; realtime_thinking: string };
      memories: { id: string; content: string; memory_class: string; source: string }[];
      pending_draft: import("./types").CoachDraft | null;
      ledger: {
        jalali: string;
        gregorian: string;
        as_of: string;
        peek: { id: string; title: string }[];
      };
      catalog?: Record<string, unknown>;
    }>("/api/coach/session/"),
  coachSay: (body: { text?: string; chip?: string }) =>
    request<{
      bubbles: { role: "user" | "assistant"; text: string }[];
      draft: import("./types").CoachDraft | null;
      prefs_saved?: string[];
    }>("/api/coach/say/", { method: "POST", body: JSON.stringify(body) }),
  /** Our TURN relay with credentials that expire on their own; empty when the relay is off. */
  coachRealtimeIce: () => request<{ ice_servers: RTCIceServer[]; ttl: number }>("/api/coach/realtime/ice/"),
  coachRealtime: (body: { sdp: string; chip?: string; interview_session_id?: string }) =>
    request<{ sdp: string; session_id?: string | null }>("/api/coach/realtime/", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  coachRealtimeDelegate: (body: { session_id: string; delegation_id: string; text: string; chip: string; history: string[] }) =>
    request<{ bubbles: { role: "user" | "assistant"; text: string }[]; draft: import("./types").CoachDraft | null; route_selection?: LiveRouteSelection }>("/api/coach/realtime/delegate/", {
      method: "POST", body: JSON.stringify(body),
    }),
  coachRealtimeDelegateConfirm: (body: { session_id: string; delegation_id: string; route: LiveRoute; text: string }) =>
    request<{ bubbles: { role: "user" | "assistant"; text: string }[]; draft: import("./types").CoachDraft | null }>("/api/coach/realtime/delegate/confirm/", {
      method: "POST", body: JSON.stringify(body),
    }),
  coachRealtimeEnd: (session_id: string, terminal_usage?: Record<string, number>) =>
    request<{
      ok: boolean;
      session_id: string;
      status: string;
      duration_seconds: number;
      cost_microusd: number;
      usage_source: string;
    }>("/api/coach/realtime/end/", {
      method: "POST",
      keepalive: true, // still delivered when the page is closing (pagehide)
      body: JSON.stringify({ session_id, terminal_usage }),
    }),
  coachTool: (body: { name: string; arguments?: Record<string, unknown> }) =>
    request<Record<string, unknown>>("/api/coach/tool/", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  memories: () =>
    request<{ memories: { id: string; content: string; memory_class: string; source: string }[] }>(
      "/api/coach/memory/"
    ),
  addMemory: (content: string) =>
    request<{ id: string; content: string }>("/api/coach/memory/", {
      method: "POST",
      body: JSON.stringify({ content }),
    }),
  deleteMemory: (id: string) =>
    request<{ ok: boolean }>(`/api/coach/memory/${id}/`, { method: "DELETE" }),
  coachPrefs: () => request<AssistantPrefs>("/api/coach/prefs/"),
  myUsage: () => request<MyUsage>("/api/auth/usage/"),
  saveCoachPrefs: (body: { realtime_voice?: string; realtime_thinking?: string; assistant_model?: string }) =>
    request<{ ok: boolean } & AssistantPrefs>("/api/coach/prefs/", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  rejectDraft: (id: string) =>
    request<{ ok: boolean }>(`/api/drafts/${id}/reject/`, { method: "POST", body: "{}" }),
  proposeAttach: (body: { child_id: string; parent_id: string; previous_draft_id?: string; idempotency_key: string }) =>
    request<import("./types").DraftProposal | ProposalJobStatus>("/api/hierarchy/propose-attach/", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  proposalJob: (id: string) => request<ProposalJobStatus>(`/api/jobs/proposals/${id}/`),
  onboarding: () => request<OnboardingSnapshot>("/api/onboarding/"),
  onboardingFocus: (body: { objective_id?: string; title?: string; idempotency_key: string }) =>
    request<{ session: OnboardingSnapshot["session"]; objective_id: string }>("/api/onboarding/focus/", { method: "POST", body: JSON.stringify(body) }),
  onboardingBrainDump: (text: string, idempotency_key: string) =>
    request<{ session: OnboardingSnapshot["session"] }>("/api/onboarding/brain-dump/", { method: "POST", body: JSON.stringify({ text, idempotency_key }) }),
  onboardingProposal: (idempotency_key: string) =>
    request<ProposalJobStatus>("/api/onboarding/proposal/", { method: "POST", body: JSON.stringify({ idempotency_key }) }),
  onboardingManualProposal: (body: { key_result: string; initiative: string; metric_target?: number | null; metric_unit?: string; idempotency_key: string }) =>
    request<import("./types").DraftProposal>("/api/onboarding/proposal/manual/", { method: "POST", body: JSON.stringify(body) }),
  rejectOnboardingProposal: () => request<{ session: OnboardingSnapshot["session"] }>("/api/onboarding/proposal/reject/", { method: "POST", body: "{}" }),
  firstMustWinVisible: () => request<{ visible: boolean; task_id: string; visible_at: string }>("/api/onboarding/first-must-win-visible/", { method: "POST", body: "{}" }),
  completeOnboarding: () => request<{ completed: boolean }>("/api/onboarding/complete/", { method: "POST", body: "{}" }),
  skipOnboarding: () => request<{ skipped: boolean }>("/api/onboarding/skip/", { method: "POST", body: "{}" }),
};

export interface ProposalJobReceipt {
  job_id: string;
  status: "queued" | "running" | "retry_wait" | "succeeded" | "failed" | "dead";
  correlation_id: string;
  poll_after_ms?: number;
}

export interface ProposalJobStatus extends ProposalJobReceipt {
  error_code: string | null;
  attempts: number;
  draft?: import("./types").DraftProposal;
}

export interface DecompositionSuggestion {
  task_id: string;
  consecutive_partly: number;
  threshold: number;
  eligible: boolean;
  continued: boolean;
  reason: "task_not_active" | "initiative_required" | "initiative_inactive" | null;
  latest_evidence_id: string | null;
  source_revision: string;
}

export interface DecompositionApplyResult {
  ok: boolean;
  already_applied?: boolean;
  source_task_id?: string;
  source_status?: "decomposed";
  task_ids: string[];
}
