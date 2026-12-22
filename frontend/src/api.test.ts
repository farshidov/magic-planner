import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { personalApi } from "./personal";
import { api, AuthError, NetworkError, SESSION_GENERATION_KEY, cookieSessionEnabled, getOfflineAccountId, getRefresh, getToken, publicRead, refreshFailureOutcome, resetConnectionMemory, restoreSession, setSession } from "./api";

function token(userId: number) {
  const payload = btoa(JSON.stringify({ user_id: userId })).replace(/=/g, "").replace(/\+/g, "-").replace(/\//g, "_");
  return `header.${payload}.signature`;
}

function jsonResponse(data: unknown, status = 200) {
  return { ok: status >= 200 && status < 300, status, json: async () => data } as Response;
}

const originalOnline = navigator.onLine;

function setOnline(value: boolean) {
  Object.defineProperty(navigator, "onLine", { configurable: true, value });
}

describe("session migration client", () => {
  beforeEach(() => {
    localStorage.clear();
    document.cookie = "csrftoken=; Max-Age=0; path=/";
    setOnline(true);
    vi.restoreAllMocks();
    setSession(null);
    resetConnectionMemory();
  });

  afterEach(() => {
    setOnline(originalOnline);
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("retries an interrupted Today read once, including a cut-off JSON body", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(new Response('{"items":['))
      .mockResolvedValueOnce(jsonResponse({ items: [] }));
    const result = api.today();
    await vi.advanceTimersByTimeAsync(501);
    await expect(result).resolves.toEqual({ items: [] });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("does not pass a partial profile to the signed-in shell", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(new Response('{"features":'))
      .mockResolvedValueOnce(jsonResponse({}));
    const result = expect(personalApi.profile()).rejects.toBeInstanceOf(NetworkError);
    await vi.advanceTimersByTimeAsync(501);
    await result;
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("stops a pending read and never retries after a change of account", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation((_path, init) =>
      new Promise<Response>((_, reject) => init?.signal?.addEventListener("abort", () => reject(new TypeError()))));
    const result = expect(api.items()).rejects.toMatchObject({ code: "session_changed" });
    await vi.advanceTimersByTimeAsync(8001);
    setSession({ access: token(20) });
    await vi.advanceTimersByTimeAsync(500);
    await result;
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("does not turn a failed login transfer into a session or replay the password", async () => {
    const answers = [
      () => Promise.reject(new TypeError("Load failed")),
      () => Promise.resolve(new Response('{"access":')),
      () => Promise.resolve(jsonResponse({})),
    ];
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation((path) =>
      path === "/api/auth/session/mode/" ? Promise.resolve(jsonResponse({ cookie_mode: true })) : answers.shift()!());
    for (let i = 1; i <= 3; i++) {
      await expect(api.login("test@example.invalid", "synthetic")).rejects.toBeInstanceOf(NetworkError);
      expect(fetchMock.mock.calls.filter(([path]) => path === "/api/auth/login/")).toHaveLength(i);
      expect(getToken()).toBeNull();
    }
  });

  it("keeps a login rejection distinct from network failure", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({ detail: "locked" }, 423));
    await expect(api.login("test@example.invalid", "synthetic")).rejects.toMatchObject({ status: 423 });
    expect(fetchMock.mock.calls.map(([path]) => path)).toEqual(["/api/auth/session/mode/", "/api/auth/login/"]);
  });

  it("does not send the password into a connection that stopped answering", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation((_path, init) =>
      new Promise<Response>((_, reject) => init?.signal?.addEventListener("abort", () => reject(new TypeError()))));
    const result = expect(api.login("test@example.invalid", "synthetic")).rejects.toBeInstanceOf(NetworkError);
    await vi.advanceTimersByTimeAsync(6001);
    await result;
    expect(fetchMock.mock.calls.map(([path]) => path)).toEqual(["/api/auth/session/mode/"]);
  });

  it("retries a stalled read on a separate connection that still carries the bearer token", async () => {
    vi.useFakeTimers();
    setSession({ access: token(7), refresh: "r" });
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockImplementationOnce((_path, init) =>
        new Promise<Response>((_, reject) => init?.signal?.addEventListener("abort", () => reject(new TypeError()))))
      .mockResolvedValueOnce(jsonResponse({ items: [] }));
    const result = api.today();
    await vi.advanceTimersByTimeAsync(8301);
    await expect(result).resolves.toEqual({ items: [] });
    const [first, second] = fetchMock.mock.calls.map(([, init]) => init!);
    expect(first.credentials).toBe("same-origin");
    expect(second.credentials).toBe("omit");
    expect(new Headers(second.headers).get("Authorization")).toBe(`Bearer ${token(7)}`);
  });

  it("sends later reads over the working connection after a stall, and returns once that one stalls", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockRejectedValueOnce(new TypeError("Load failed"))
      .mockResolvedValueOnce(jsonResponse([]))
      .mockResolvedValueOnce(jsonResponse({ batches: [], keep_days: 30 }))
      .mockRejectedValueOnce(new TypeError("Load failed"))
      .mockResolvedValueOnce(jsonResponse({ installed: [], focus_id: null }));
    const items = api.items();
    await vi.advanceTimersByTimeAsync(301);
    await expect(items).resolves.toEqual([]);
    await expect(api.trash()).resolves.toMatchObject({ keep_days: 30 });
    const packs = api.getPacks();
    await vi.advanceTimersByTimeAsync(301);
    await expect(packs).resolves.toMatchObject({ installed: [] });
    expect(fetchMock.mock.calls.map(([, init]) => init!.credentials))
      .toEqual(["same-origin", "omit", "omit", "omit", "same-origin"]);
  });

  it("bounds reads outside startup too, but not while the body keeps arriving", async () => {
    vi.useFakeTimers();
    const encoder = new TextEncoder();
    const slowBody = new ReadableStream<Uint8Array>({
      start(controller) {
        const parts = ['{"batches":[', "],", '"keep_days":30}'];
        parts.forEach((part, index) => setTimeout(() => {
          controller.enqueue(encoder.encode(part));
          if (index === parts.length - 1) controller.close();
        }, (index + 1) * 6_000));
      },
    });
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(new Response(slowBody))
      .mockImplementationOnce((_path, init) =>
        new Promise<Response>((_, reject) => init?.signal?.addEventListener("abort", () => reject(new TypeError()))))
      .mockResolvedValueOnce(jsonResponse({ installed: [], focus_id: null }));
    const trash = api.trash();
    await vi.advanceTimersByTimeAsync(18_001);
    await expect(trash).resolves.toMatchObject({ keep_days: 30 });
    const packs = api.getPacks();
    await vi.advanceTimersByTimeAsync(20_301);
    await expect(packs).resolves.toMatchObject({ installed: [] });
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("gives the login screen an answer when its public check stalls on both connections", async () => {
    vi.useFakeTimers();
    vi.spyOn(globalThis, "fetch").mockImplementation((_path, init) =>
      new Promise<Response>((_, reject) => init?.signal?.addEventListener("abort", () => reject(new TypeError()))));
    const result = publicRead("/api/auth/capabilities/");
    await vi.advanceTimersByTimeAsync(40_301);
    await expect(result).resolves.toBeNull();
  });

  it("posts the exact explicit notification outcome", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({ accepted: true }, 202));
    await api.reportNotification({ kind: "permission", result: "denied" });
    expect(fetchMock).toHaveBeenCalledWith("/api/decisions/notification-report/", expect.objectContaining({ method: "POST", body: JSON.stringify({ kind: "permission", result: "denied" }) }));
  });

  it("keeps summary previews and click telemetry on their dedicated contracts", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ delivery_kind: "morning_digest", local_date: "2026-11-16", meaningful: true, payload: { body: "مرور صبح" } }))
      .mockResolvedValueOnce(jsonResponse({ accepted: true }, 202));
    await expect(api.notificationSummary("morning_digest", "2026-11-16")).resolves.toMatchObject({ meaningful: true });
    await expect(api.pushEvent({ event: "click", delivery_id: "00000000-0000-0000-0000-000000000001", delivery_kind: "morning_digest", local_date: "2026-11-16" })).resolves.toEqual({ accepted: true });
    expect(fetchMock.mock.calls[0][0]).toBe("/api/notifications/summary/?kind=morning_digest&date=2026-11-16");
    expect(fetchMock.mock.calls[1][0]).toBe("/api/push/events/");
  });

  it("sends release update click telemetry without a local reminder date", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({ accepted: true }, 202));
    await expect(api.pushEvent({
      event: "click",
      delivery_id: "00000000-0000-0000-0000-000000000002",
      delivery_kind: "release_update",
      release_version: "0.8.1",
    })).resolves.toEqual({ accepted: true });
    const body = JSON.parse(String(fetchMock.mock.calls[0][1]?.body));
    expect(body).toEqual({
      event: "click",
      delivery_id: "00000000-0000-0000-0000-000000000002",
      delivery_kind: "release_update",
      release_version: "0.8.1",
    });
  });

  it("keeps the existing local refresh-token flow when the server reports legacy mode", async () => {
    localStorage.setItem("wg_access", token(31));
    localStorage.setItem("wg_refresh", "legacy-refresh");
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({ cookie_mode: false }));

    await expect(restoreSession()).resolves.toBe(true);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(cookieSessionEnabled()).toBe(false);
    expect(getToken()).toBe(token(31));
    expect(getRefresh()).toBe("legacy-refresh");
  });

  it("migrates the old refresh token once and keeps both tokens out of local storage", async () => {
    localStorage.setItem("wg_refresh", "old-refresh");
    const access = token(42);
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      if (String(input) === "/api/auth/session/mode/") {
        document.cookie = "csrftoken=csrf-1; path=/";
        return jsonResponse({ cookie_mode: true });
      }
      expect(String(input)).toBe("/api/auth/cookie/migrate/");
      expect(init?.headers).toBeInstanceOf(Headers);
      const headers = init?.headers as Headers;
      expect(headers.get("X-CSRFToken")).toBe("csrf-1");
      expect(JSON.parse(String(init?.body))).toEqual({ refresh: "old-refresh" });
      expect(init?.credentials).toBe("same-origin");
      return jsonResponse({ access, session_id: 9, cookie_mode: true });
    });

    await expect(restoreSession()).resolves.toBe(true);

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(cookieSessionEnabled()).toBe(true);
    expect(getToken()).toBe(access);
    expect(getRefresh()).toBeNull();
    expect(localStorage.getItem("wg_access")).toBeNull();
    expect(localStorage.getItem("wg_refresh")).toBeNull();
    expect(localStorage.getItem("wg_offline_account_id")).toBe("42");
  });

  it("does not erase a legacy refresh token until the server confirms migration", async () => {
    localStorage.setItem("wg_refresh", "old-refresh");
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      if (String(input) === "/api/auth/session/mode/") {
        document.cookie = "csrftoken=csrf-1; path=/";
        return jsonResponse({ cookie_mode: true });
      }
      return jsonResponse({ detail: "temporary failure" }, 503);
    });

    await expect(restoreSession()).resolves.toBe(false);

    expect(cookieSessionEnabled()).toBe(true);
    expect(localStorage.getItem("wg_refresh")).toBe("old-refresh");
    expect(localStorage.getItem("wg_access")).toBeNull();
  });

  it("refreshes from the HttpOnly cookie after a new app boot", async () => {
    localStorage.setItem("wg_auth_cookie_mode", "1");
    localStorage.setItem("wg_offline_account_id", "52");
    document.cookie = "csrftoken=csrf-2; path=/";
    const access = token(52);
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      if (String(input) === "/api/auth/session/mode/") return jsonResponse({ cookie_mode: true });
      expect(String(input)).toBe("/api/auth/cookie/refresh/");
      expect((init?.headers as Headers).get("X-CSRFToken")).toBe("csrf-2");
      return jsonResponse({ access, session_id: 10, cookie_mode: true });
    });

    await expect(restoreSession()).resolves.toBe(true);

    expect(getToken()).toBe(access);
    expect(getRefresh()).toBeNull();
    expect(localStorage.getItem("wg_access")).toBeNull();
  });

  it("refreshes without waiting for the mode check when cookie mode is already known", async () => {
    localStorage.setItem("wg_auth_cookie_mode", "1");
    const access = token(54);
    let releaseMode: (value: Response) => void = () => undefined;
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      if (String(input) === "/api/auth/session/mode/") return new Promise<Response>((resolve) => { releaseMode = resolve; });
      return Promise.resolve(jsonResponse({ access, session_id: 12, cookie_mode: true }));
    });

    // Resolves while the mode check is still in flight.
    await expect(restoreSession()).resolves.toBe(true);
    expect(getToken()).toBe(access);
    releaseMode(jsonResponse({ cookie_mode: true }));
  });

  it("falls back to the legacy session when the server left cookie mode", async () => {
    localStorage.setItem("wg_auth_cookie_mode", "1");
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      if (String(input) === "/api/auth/session/mode/") return jsonResponse({ cookie_mode: false });
      return jsonResponse({ detail: "cookie sessions are off" }, 403);
    });

    await expect(restoreSession()).resolves.toBe(false);
    expect(cookieSessionEnabled()).toBe(false);
  });

  it("retries once when another tab wins cookie refresh rotation", async () => {
    localStorage.setItem("wg_auth_cookie_mode", "1");
    document.cookie = "csrftoken=csrf-2; path=/";
    let refreshAttempts = 0;
    const access = token(53);
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      if (String(input) === "/api/auth/session/mode/") return jsonResponse({ cookie_mode: true });
      refreshAttempts += 1;
      return refreshAttempts === 1
        ? jsonResponse({ code: "session_expired" }, 401)
        : jsonResponse({ access, session_id: 11, cookie_mode: true });
    });

    await expect(restoreSession()).resolves.toBe(true);

    expect(refreshAttempts).toBe(2);
    expect(getToken()).toBe(access);
  });

  it("opens the account-scoped offline cache without restoring a bearer token", async () => {
    localStorage.setItem("wg_auth_cookie_mode", "1");
    localStorage.setItem("wg_offline_account_id", "63");
    setOnline(false);
    const fetchMock = vi.spyOn(globalThis, "fetch");

    await expect(restoreSession()).resolves.toBe(true);

    expect(fetchMock).not.toHaveBeenCalled();
    expect(getOfflineAccountId()).toBe("63");
    expect(getToken()).toBeNull();
  });

  it("rejects a stale tab before it can read and use another account's legacy token", async () => {
    setSession({ access: token(11), refresh: "first", session_id: 1 });
    localStorage.setItem(SESSION_GENERATION_KEY, "new-tab");
    localStorage.setItem("wg_access", token(22));
    const fetchMock = vi.spyOn(globalThis, "fetch");

    await expect(api.capture({ title: "کار" })).rejects.toMatchObject({ code: "session_changed" });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("does not resend a mutation when the browser session changes during cookie refresh", async () => {
    setSession({ access: token(11), cookie_mode: true, session_id: 1 });
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (path) => {
      if (path === "/api/capture/") return jsonResponse({}, 401);
      localStorage.setItem(SESSION_GENERATION_KEY, "new-tab");
      localStorage.setItem("wg_offline_account_id", "22");
      return jsonResponse({ access: token(22), cookie_mode: true, session_id: 2 });
    });

    await expect(api.capture({ title: "کار" })).rejects.toMatchObject({ code: "session_changed" });
    expect(fetchMock.mock.calls.map(([path]) => path)).toEqual(["/api/capture/", "/api/auth/cookie/refresh/"]);
    expect(localStorage.getItem("wg_offline_account_id")).toBe("22");
    expect(getToken()).toBe(token(11));
  });

  it("settles cookie startup to the scoped offline account when refresh rejects", async () => {
    localStorage.setItem("wg_auth_cookie_mode", "1");
    localStorage.setItem("wg_offline_account_id", "11");
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("disconnected"));

    await expect(restoreSession()).resolves.toBe(true);
    expect(getToken()).toBeNull();
    expect(getOfflineAccountId()).toBe("11");
  });

  it("keeps the session when the refresh never reaches the server", async () => {
    setSession({ access: token(11), cookie_mode: true, session_id: 1 });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (path) => {
      if (path === "/api/today/") return jsonResponse({}, 401);
      throw new TypeError("network down");
    });
    await expect(api.today()).rejects.toBeInstanceOf(NetworkError);
    expect(getToken()).toBe(token(11));
  });

  it("keeps the session when refresh hits a 502 during a deploy", async () => {
    setSession({ access: token(12), refresh: "r", session_id: 1 });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (path) =>
      path === "/api/auth/refresh/" ? jsonResponse({}, 502) : jsonResponse({}, 401));
    const error = await api.today().catch((reason) => reason);
    expect(error).toBeInstanceOf(NetworkError);
    expect(error).not.toBeInstanceOf(AuthError);
    expect(getRefresh()).toBe("r");
  });

  it("retains a saved bearer session when the startup mode check times out", async () => {
    vi.useFakeTimers();
    try {
      setSession({ access: token(11), refresh: "r", session_id: 1 });
      vi.spyOn(globalThis, "fetch").mockImplementation(() => new Promise<Response>(() => {}));
      const restoring = restoreSession();
      await vi.advanceTimersByTimeAsync(8001);
      await expect(restoring).resolves.toBe(true);
      expect(getRefresh()).toBe("r");
    } finally { vi.useRealTimers(); }
  });

  it("keeps a sibling tab's successful rotation after a late rejection", async () => {
    setSession({ access: token(11), refresh: "r", session_id: 1 });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (path) => {
      if (path === "/api/auth/refresh/") {
        setSession({ access: token(11), refresh: "next", session_id: 1 }, true);
        return jsonResponse({ detail: "expired" }, 401);
      }
      return getRefresh() === "next" ? jsonResponse({ items: [] }) : jsonResponse({}, 401);
    });
    await expect(api.today()).resolves.toEqual({ items: [] });
    expect(getRefresh()).toBe("next");
  });

  it("reuses the nonce after a dropped response and discards it on success", async () => {
    setSession({ access: token(11), refresh: "r", session_id: 1 });
    const attempts: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (path, init) => {
      if (path === "/api/auth/refresh/") {
        attempts.push(JSON.parse(String(init?.body)).retry_id);
        if (attempts.length === 1) throw new TypeError("disconnected");
        return jsonResponse({ access: token(11), refresh: "next", session_id: 1 });
      }
      return getRefresh() === "next" ? jsonResponse({ items: [] }) : jsonResponse({}, 401);
    });
    await expect(api.today()).rejects.toBeInstanceOf(NetworkError);
    await expect(api.today()).resolves.toEqual({ items: [] });
    expect(attempts[0]).toBeTruthy();
    expect(attempts[1]).toBe(attempts[0]);
    expect(localStorage.getItem("wg_refresh_retry")).toBeNull();
  });

  it.each([403, 408, 429, 502])("preserves bearer tokens on gateway error %s", async (status) => {
    setSession({ access: token(13), refresh: "r", session_id: 1 });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (path) =>
      jsonResponse({}, path === "/api/auth/refresh/" ? status : 401));
    await expect(api.today()).rejects.toBeInstanceOf(NetworkError);
    expect(getRefresh()).toBe("r");
  });

  it("signs out only when the server refuses the session", async () => {
    setSession({ access: token(13), refresh: "r", session_id: 1 });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (path) =>
      path === "/api/auth/refresh/" ? jsonResponse({ code: "token_not_valid" }, 401) : jsonResponse({}, 401));
    await expect(api.today()).rejects.toBeInstanceOf(AuthError);
    expect(getRefresh()).toBeNull();
  });

  it("treats only busy or unreachable servers as unavailable", () => {
    expect([0, 429, 500, 502, 503].map(refreshFailureOutcome)).toEqual(Array(5).fill("unavailable"));
    expect([400, 401, 403].map(refreshFailureOutcome)).toEqual(Array(3).fill("invalid"));
  });

  it("uses the cookie logout route and includes the CSRF token", async () => {
    document.cookie = "csrftoken=csrf-3; path=/";
    setSession({ access: token(74), cookie_mode: true });
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({ ok: true }));

    await api.logout("all");

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [path, init] = fetchMock.mock.calls[0];
    expect(path).toBe("/api/auth/cookie/logout/");
    expect(JSON.parse(String(init?.body))).toEqual({ all: true });
    expect((init?.headers as Headers).get("X-CSRFToken")).toBe("csrf-3");
  });
});
