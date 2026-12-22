/** Mic and notification prompts must run from a user gesture. */

export type MicStatus = "granted" | "denied" | "unavailable";
export type NotifStatus = "granted" | "denied" | "default" | "unsupported";

const PUSH_DEVICE_KEY = "wg_push_device_id";

export function pushDeviceId(): string {
  try {
    const existing = localStorage.getItem(PUSH_DEVICE_KEY);
    if (existing && /^[0-9a-f-]{36}$/i.test(existing)) return existing;
    const next = crypto.randomUUID();
    localStorage.setItem(PUSH_DEVICE_KEY, next);
    return next;
  } catch {
    return crypto.randomUUID();
  }
}

function base64UrlBytes(value: string): Uint8Array {
  const padded = value.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(value.length / 4) * 4, "=");
  const binary = atob(padded);
  return Uint8Array.from(binary, (character) => character.charCodeAt(0));
}

function base64Url(buffer: ArrayBuffer | null): string {
  if (!buffer) return "";
  const bytes = new Uint8Array(buffer);
  let binary = "";
  bytes.forEach((byte) => { binary += String.fromCharCode(byte); });
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

export interface PushSubscriptionPayload {
  device_id: string;
  endpoint: string;
  p256dh: string;
  auth: string;
  browser: string;
  platform: string;
}

export function pushSupported(): boolean {
  return typeof window !== "undefined"
    && "serviceWorker" in navigator
    && "PushManager" in window
    && typeof Notification !== "undefined";
}

export async function subscribeForWebPush(publicKey: string, deviceId: string): Promise<PushSubscriptionPayload> {
  if (!pushSupported() || Notification.permission !== "granted") throw new Error("push_unsupported_or_not_granted");
  const registration = await navigator.serviceWorker.ready;
  const manager = registration.pushManager;
  let subscription = await manager.getSubscription();
  const desiredKey = base64UrlBytes(publicKey);
  if (subscription) {
    const oldKey = base64Url(subscription.options.applicationServerKey);
    const nextKey = base64Url(desiredKey.buffer as ArrayBuffer);
    if (oldKey && oldKey !== nextKey) {
      await subscription.unsubscribe();
      subscription = null;
    }
  }
  if (!subscription) {
    subscription = await manager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: desiredKey as BufferSource,
    });
  }
  const json = subscription.toJSON();
  const p256dh = json.keys?.p256dh || "";
  const auth = json.keys?.auth || "";
  if (!subscription.endpoint || !p256dh || !auth) throw new Error("push_subscription_invalid");
  const agent = navigator.userAgent;
  const browser = /Edg\//.test(agent) ? "edge" : /Firefox\//.test(agent) ? "firefox" : /Chrome\//.test(agent) ? "chrome" : /Safari\//.test(agent) ? "safari" : "other";
  const platform = /iPhone|iPad|iPod/.test(agent) ? "ios" : /Android/.test(agent) ? "android" : /Mac/.test(agent) ? "macos" : /Win/.test(agent) ? "windows" : "other";
  return { device_id: deviceId, endpoint: subscription.endpoint, p256dh, auth, browser, platform };
}

const PUSH_OPT_OUT_PREFIX = "wg_push_opt_out:";

/** The user switched scheduled reminders off on this device («خاموش کردن»). Only that stops auto re-subscribe. */
export function pushOptedOut(deviceId: string): boolean {
  try {
    return localStorage.getItem(`${PUSH_OPT_OUT_PREFIX}${deviceId}`) === "1";
  } catch {
    return false;
  }
}

export function setPushOptedOut(deviceId: string, optedOut: boolean): void {
  try {
    if (optedOut) localStorage.setItem(`${PUSH_OPT_OUT_PREFIX}${deviceId}`, "1");
    else localStorage.removeItem(`${PUSH_OPT_OUT_PREFIX}${deviceId}`);
  } catch { /* storage is optional */ }
}

export type PushSyncAction = "subscribe" | "revoke" | "none";

/**
 * What to do with this device's push subscription on app start / resume.
 *
 * The browser loses its subscription on its own (iOS, a service-worker reset, the
 * «بارگذاری نسخهٔ جدید» escape hatch). With permission still granted the fix is to
 * subscribe again, never to delete the server record: that silently ended every reminder.
 * Only a denied permission revokes; an explicit opt-out or an unknown permission leaves it alone.
 */
export function pushSyncAction(input: {
  available: boolean;
  hasPublicKey: boolean;
  serverSubscribed: boolean;
  permission: NotifStatus;
  supported: boolean;
  optedOut: boolean;
}): PushSyncAction {
  if (!input.supported) return "none";
  if (input.permission === "denied") return input.serverSubscribed ? "revoke" : "none";
  if (input.permission !== "granted" || input.optedOut) return "none";
  if (!input.available || !input.hasPublicKey) return "none";
  return "subscribe";
}

export async function browserPushSubscription(): Promise<PushSubscription | null> {
  if (!pushSupported()) return null;
  try {
    const registration = await navigator.serviceWorker.ready;
    return await registration.pushManager.getSubscription();
  } catch {
    return null;
  }
}

export async function unsubscribeWebPush(): Promise<void> {
  if (!pushSupported()) return;
  try {
    const registration = await navigator.serviceWorker.getRegistration();
    const subscription = await registration?.pushManager.getSubscription();
    if (subscription) await subscription.unsubscribe();
  } catch {
    /* the server-side device revoke still applies */
  }
}

export function notificationStatus(): NotifStatus {
  if (typeof Notification === "undefined") return "unsupported";
  return Notification.permission;
}

export async function requestNotifications(): Promise<NotifStatus> {
  if (typeof Notification === "undefined") return "unsupported";
  if (Notification.permission === "granted") return "granted";
  if (Notification.permission === "denied") return "denied";
  try {
    const r = await Notification.requestPermission();
    if (r === "granted") return "granted";
    if (r === "denied") return "denied";
    return "default";
  } catch {
    return "unsupported";
  }
}

const foregroundNotifications = new Map<string, Notification>();
let notificationGeneration = 0;

export async function clearNotifications(): Promise<void> {
  notificationGeneration += 1;
  foregroundNotifications.forEach((notification) => notification.close());
  foregroundNotifications.clear();
  try {
    const registration = await navigator.serviceWorker?.getRegistration();
    const notifications = await registration?.getNotifications();
    notifications?.forEach((notification) => notification.close());
  } catch { /* the browser registration may be unavailable */ }
}

export async function notifyUser(opts: {
  title: string;
  body?: string;
  tag?: string;
  silent?: boolean;
  url?: string;
  delivery_id?: string;
  delivery_kind?: string;
  local_date?: string;
}): Promise<boolean> {
  if (typeof Notification === "undefined" || Notification.permission !== "granted") return false;
  const generation = notificationGeneration;
  const payload = {
    type: "notify" as const,
    title: opts.title,
    body: opts.body || "",
    tag: opts.tag || "workgraph",
    silent: Boolean(opts.silent),
    renotify: false,
    url: opts.url,
    delivery_id: opts.delivery_id,
    delivery_kind: opts.delivery_kind,
    local_date: opts.local_date,
  };
  try {
    const reg = await navigator.serviceWorker?.ready;
    if (generation !== notificationGeneration) return false;
    if (reg?.active) {
      reg.active.postMessage(payload);
      return true;
    }
  } catch {
    /* fall through */
  }
  if (generation !== notificationGeneration) return false;
  try {
    const n = new Notification(opts.title, {
      body: opts.body,
      tag: opts.tag,
      silent: opts.silent,
      lang: "fa",
      dir: "rtl",
      icon: "/icon-192.png?v=lift-c3-2",
    });
    foregroundNotifications.get(payload.tag)?.close();
    foregroundNotifications.set(payload.tag, n);
    n.onclose = () => { if (foregroundNotifications.get(payload.tag) === n) foregroundNotifications.delete(payload.tag); };
    n.onclick = () => {
      if (generation !== notificationGeneration) return;
      window.focus();
      if (opts.url && opts.url.startsWith("/")) window.history.pushState({}, "", opts.url);
      n.close();
    };
    return true;
  } catch {
    return false;
  }
}

/** One audible ping so the user can tell permission actually fires an OS banner. */
export async function pingTestNotification(): Promise<boolean> {
  return notifyUser({
    title: "یادآوری روشن شد",
    body: "اگر این را دیدید، اعلان‌ها روی این دستگاه کار می‌کنند.",
    tag: "wg-test-ping",
  });
}

export async function requestMic(): Promise<MicStatus> {
  if (!navigator.mediaDevices?.getUserMedia) return "unavailable";
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    stream.getTracks().forEach((t) => t.stop());
    return "granted";
  } catch (e) {
    const name = e instanceof DOMException ? e.name : "";
    if (name === "NotAllowedError" || name === "PermissionDeniedError" || name === "SecurityError") {
      return "denied";
    }
    return "unavailable";
  }
}

export function speechRecognitionCtor(): (new () => BrowserSpeechRec) | null {
  const w = window as Window & {
    webkitSpeechRecognition?: new () => BrowserSpeechRec;
    SpeechRecognition?: new () => BrowserSpeechRec;
  };
  return w.SpeechRecognition || w.webkitSpeechRecognition || null;
}

export interface BrowserSpeechRec extends EventTarget {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  start(): void;
  abort(): void;
  onresult: ((ev: { results: { length: number; [i: number]: { 0: { transcript: string }; isFinal?: boolean } } }) => void) | null;
  onerror: ((ev: { error?: string }) => void) | null;
  onend: (() => void) | null;
}

export function micErrorFa(status: MicStatus): string {
  if (status === "denied") return "دسترسی میکروفون رد شد. از تنظیمات مرورگر اجازه بدهید.";
  return "این دستگاه ورودی صدا ندارد. متن را بنویسید.";
}

export function speechErrorFa(code?: string): string | null {
  if (!code || code === "aborted" || code === "no-speech") return null;
  if (code === "not-allowed") return "دسترسی میکروفون رد شد. از تنظیمات مرورگر اجازه بدهید.";
  if (code === "service-not-allowed") return "تشخیص گفتار در این مرورگر بسته است.";
  if (code === "audio-capture") return "میکروفون پیدا نشد.";
  return "صدا گرفته نشد. دوباره بزنید یا بنویسید.";
}
