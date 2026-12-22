const CACHE = "workgraph-v74"; // keep in sync with SW_CACHE in src/version.ts
// Filled in at build time by scripts/precache-plugin.mjs. "dev" = Vite dev server: no precache.
const PRECACHE = [];
// SHA-256 of every hashed build file, also filled in at build time. Empty in dev.
const ASSET_SHA256 = {};
const BUILD = "dev";
const VERSION = "dev";
const DEV = BUILD === "dev";
// One cache per build. The previous build's cache is kept so a page that is still open
// can load its own lazy chunks; anything older is removed on activate.
const VERSION_CACHE = DEV ? CACHE : `${CACHE}-${BUILD}`;
const META_CACHE = "workgraph-meta";
const META_KEY = "/__workgraph_cache_state";
// A notification tap waiting for the app (see openFromNotification; read by src/pushOpen.ts).
const PENDING_OPEN_KEY = "/__workgraph_pending_open";
const SHELL = [
  "/manifest.json", "/favicon-32.png?v=lift-c3-2", "/apple-touch-icon.png",
  "/apple-touch-icon-lift3-120.png", "/apple-touch-icon-lift3-152.png",
  "/apple-touch-icon-lift3-167.png", "/apple-touch-icon-lift3-180.png",
  "/icon.svg?v=lift-c3-2", "/icon-192.png?v=lift-c3-2", "/icon-512.png?v=lift-c3-2",
  "/icon-maskable-192.png?v=lift-c3-2", "/icon-maskable-512.png?v=lift-c3-2",
];

function bypass(url) {
  const path = url.pathname;
  if (url.origin !== self.location.origin) return true;
  if (path.startsWith("/api/") || path.startsWith("/admin")) return true;
  if (path === "/version.json" || path.startsWith("/version.json")) return true;
  if (path === "/sw.js") return true;
  return false;
}

/** App routes (not files): everything the SPA itself renders. */
function isAppRoute(url) {
  // The explicit install/recovery link opens the same shell as the root URL.
  return url.pathname === "/index.html" || !/\.[a-z0-9]+$/i.test(url.pathname);
}

function deliveryData(data) {
  return {
    url: data.url || "/",
    delivery_id: data.delivery_id || null,
    delivery_kind: data.delivery_kind || null,
    local_date: data.local_date || null,
    release_version: data.release_version || null,
    action_token: typeof data.action_token === "string" ? data.action_token : null,
    snooze_minutes: Number.isInteger(data.snooze_minutes) ? data.snooze_minutes : null,
    item_id: typeof data.item_id === "string" ? data.item_id : null,
  };
}

/** Buttons a reminder may carry. Android/desktop Chrome show up to two; iOS shows none. */
const ITEM_ACTIONS = new Set(["done", "snooze", "dropped"]);

function notificationOptions(data) {
  const actions = Array.isArray(data.actions) && typeof data.action_token === "string"
    ? data.actions
        .filter((a) => a && ITEM_ACTIONS.has(a.action) && typeof a.title === "string")
        .slice(0, 2)
        .map((a) => ({ action: a.action, title: a.title.slice(0, 40) }))
    : [];
  return {
    body: data.body || "",
    tag: data.tag || "workgraph",
    renotify: Boolean(data.renotify && data.tag),
    requireInteraction: Boolean(data.require_interaction),
    lang: "fa",
    dir: "rtl",
    icon: "/icon-192.png?v=lift-c3-2",
    silent: Boolean(data.silent),
    actions,
    data: deliveryData(data),
  };
}

/**
 * A reminder button was tapped. Record it on the server with the push's own token, so the
 * app does not have to open. If that fails, leave a notification that opens the item.
 */
async function actOnItem(notification, action) {
  const data = notification.data || {};
  let ok = false;
  try {
    const res = await fetch("/api/push/act/", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "omit",
      body: JSON.stringify({ token: data.action_token, action, minutes: data.snooze_minutes }),
    });
    ok = res.ok;
  } catch {
    ok = false;
  }
  if (ok) {
    const clients = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    clients.forEach((client) => client.postMessage({ type: "push-item-acted", action }));
    return;
  }
  await self.registration.showNotification("ثبت نشد", {
    body: `${notification.body || ""}\nبرای ثبت، کار را باز کنید.`.trim(),
    tag: notification.tag || "workgraph",
    lang: "fa",
    dir: "rtl",
    icon: "/icon-192.png?v=lift-c3-2",
    data: { url: data.url || "/" },
  });
}

function safeTarget(notification) {
  let target = "/";
  try {
    const requested = new URL(notification.data?.url || "/", self.location.origin);
    if (requested.origin !== self.location.origin) return target;
    const deliveryId = String(notification.data?.delivery_id || "");
    const deliveryKind = String(notification.data?.delivery_kind || "");
    const localDate = String(notification.data?.local_date || "");
    const releaseVersion = String(notification.data?.release_version || "");
    if (deliveryId && /^[0-9a-f-]{36}$/i.test(deliveryId) && deliveryKind === "release_update" && /^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/.test(releaseVersion)) {
      requested.searchParams.set("wg_push_delivery_id", deliveryId);
      requested.searchParams.set("wg_push_delivery_kind", deliveryKind);
      requested.searchParams.set("wg_release_version", releaseVersion);
      requested.searchParams.set("wg_update", "1");
    } else if (deliveryId && /^[0-9a-f-]{36}$/i.test(deliveryId) && /^(morning_digest|night_summary|item_reminder)$/.test(deliveryKind) && /^\d{4}-\d{2}-\d{2}$/.test(localDate)) {
      requested.searchParams.set("wg_push_delivery_id", deliveryId);
      requested.searchParams.set("wg_push_delivery_kind", deliveryKind);
      requested.searchParams.set("wg_push_local_date", localDate);
    }
    const token = String(notification.data?.action_token || "");
    if (token && deliveryKind === "item_reminder" && /^[A-Za-z0-9:_\-.]{1,512}$/.test(token)) {
      // The quick card (انجام شد / کنار گذاشتن / تعویق) instead of the item sheet. The token
      // rides in the fragment, which never reaches a server log.
      requested.searchParams.delete("item");
      const itemId = String(notification.data?.item_id || "");
      // The item rides along so an expired token still leads somewhere (open the item).
      requested.hash = `remind=${encodeURIComponent(token)}${/^[0-9a-f-]{36}$/i.test(itemId) ? `&item=${itemId}` : ""}`;
    }
    target = requested.pathname + requested.search + requested.hash;
  } catch {
    target = "/";
  }
  return target;
}

/**
 * True when a response for a hashed build file has exactly the bytes of this build.
 * On stalled routes a download can end early and still look complete; such a copy in
 * the cache broke every later start ("Unexpected end of script"), even on a good link.
 * Files without a recorded hash (dev, an older build's chunks) are accepted.
 */
async function intact(url, res) {
  const path = new URL(url, self.location.origin).pathname;
  const expected = ASSET_SHA256[path];
  if (!expected) return true;
  if (!res || !res.ok) return false;
  try {
    const digest = await crypto.subtle.digest("SHA-256", await res.clone().arrayBuffer());
    const hex = Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
    return hex === expected;
  } catch {
    return false;
  }
}

/**
 * Downloads a build file and returns it only if it is complete. The second attempt
 * bypasses the browser's HTTP cache, which can hold the same cut-off copy.
 */
async function fetchIntact(url) {
  let res = null;
  for (const mode of ["no-cache", "reload"]) {
    try {
      res = await fetch(url, { cache: mode });
    } catch {
      res = null;
      continue;
    }
    if (res.ok && (await intact(url, res))) return res;
  }
  throw new Error(`incomplete ${url}${res ? `: ${res.status}` : ""}`);
}

async function putFresh(cache, url) {
  await cache.put(url, await fetchIntact(url));
}

/** Drops and downloads again every file of this build whose cached copy is not intact. */
async function repairBuildCache() {
  const cache = await caches.open(VERSION_CACHE);
  let repaired = 0;
  await Promise.all(Object.keys(ASSET_SHA256).map(async (url) => {
    const cached = await cache.match(url);
    if (!cached || (await intact(url, cached))) return;
    await cache.delete(url);
    repaired++;
    if (PRECACHE.includes(url)) await putFresh(cache, url).catch(() => undefined);
  }));
  // Older builds' caches may hold a broken copy under the same name; never serve it.
  const keys = (await caches.keys()).filter((key) => key !== VERSION_CACHE && key !== META_CACHE);
  await Promise.all(keys.map(async (key) => {
    const other = await caches.open(key);
    await Promise.all(Object.keys(ASSET_SHA256).map(async (url) => {
      const cached = await other.match(url);
      if (cached && !(await intact(url, cached))) await other.delete(url);
    }));
  }));
  return repaired;
}

async function installDev() {
  const cache = await caches.open(VERSION_CACHE);
  await cache.addAll(SHELL).catch(() => undefined);
  const res = await fetch("/").catch(() => null);
  if (res && res.ok) await cache.put("/", res);
}

/**
 * Precache this build. Hashed files that an earlier build already cached are copied
 * instead of downloaded, so a release only fetches what changed. Install fails (and the
 * current worker stays) if the served index.html does not belong to this build.
 */
async function installBuild() {
  const cache = await caches.open(VERSION_CACHE);
  const shell = await fetch("/", { cache: "no-store" });
  if (!shell.ok) throw new Error(`shell: ${shell.status}`);
  const html = await shell.clone().text();
  const referenced = html.match(/\/assets\/[^"'\s>]+/g) || [];
  if (!referenced.length || referenced.some((url) => !PRECACHE.includes(url))) {
    throw new Error("served index.html does not match this build");
  }
  await Promise.all([
    ...SHELL.map((url) => putFresh(cache, url).catch(() => undefined)),
    ...PRECACHE.map(async (url) => {
      // Reuse an earlier build's copy only if it is complete.
      const existing = await caches.match(url);
      if (existing && (await intact(url, existing))) return cache.put(url, existing);
      return putFresh(cache, url);
    }),
  ]);
  await cache.put("/", shell);
}

async function rotateCaches() {
  const meta = await caches.open(META_CACHE);
  const stored = await meta.match(META_KEY).then((res) => (res ? res.json() : null)).catch(() => null);
  const keys = await caches.keys();
  let previous = null;
  let keep;
  if (stored && typeof stored.current === "string") {
    previous = stored.current !== VERSION_CACHE ? stored.current : stored.previous || null;
    keep = new Set([VERSION_CACHE, META_CACHE, previous].filter(Boolean));
  } else {
    // First worker that rotates: older caches belong to pages that may still be open.
    keep = new Set(keys);
  }
  await meta.put(META_KEY, new Response(JSON.stringify({ current: VERSION_CACHE, previous })));
  await Promise.all(keys.filter((key) => !keep.has(key)).map((key) => caches.delete(key)));
}

self.addEventListener("install", (event) => {
  event.waitUntil((DEV ? installDev() : installBuild()).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(rotateCaches().then(() => self.clients.claim()));
});

function networkFirst(request, fallbackKey) {
  return fetch(request)
    .then((res) => {
      if (res.ok) {
        const copy = res.clone();
        caches.open(VERSION_CACHE).then((c) => c.put(request, copy));
      }
      return res;
    })
    .catch(() => caches.match(request).then((cached) => cached || (fallbackKey ? caches.match(fallbackKey) : undefined)));
}

async function deleteEverywhere(path) {
  const keys = (await caches.keys()).filter((key) => key !== META_CACHE);
  await Promise.all(keys.map(async (key) => (await caches.open(key)).delete(path)));
}

async function serveAsset(request, path) {
  // This build's cache was checked at install; older caches only fill in old lazy chunks.
  const own = await caches.open(VERSION_CACHE).then((c) => c.match(request)).catch(() => undefined);
  const cached = own || (await caches.match(request));
  if (cached && (await intact(path, cached))) return cached;
  if (!ASSET_SHA256[path]) {
    const res = await fetch(request);
    if (res.ok) {
      const copy = res.clone();
      caches.open(VERSION_CACHE).then((c) => c.put(request, copy)).catch(() => undefined);
    }
    return res;
  }
  // A broken cached copy is replaced; a broken download is never stored.
  try {
    const res = await fetchIntact(path);
    if (cached) await deleteEverywhere(path).catch(() => undefined);
    await caches.open(VERSION_CACHE).then((c) => c.put(path, res.clone())).catch(() => undefined);
    return res;
  } catch {
    // Better a load error the page can report and repair than a script that cannot parse.
    return Response.error();
  }
}

self.addEventListener("fetch", (event) => {
  if (event.request.method !== "GET") return;
  const url = new URL(event.request.url);
  if (bypass(url)) return;
  if (event.request.mode === "navigate") {
    if (DEV || !isAppRoute(url)) {
      event.respondWith(networkFirst(event.request, "/"));
      return;
    }
    // The app shell of this build opens instantly, even on a slow or stalled link.
    // New releases arrive as a new worker (sw.js changes with every build).
    event.respondWith(
      caches.open(VERSION_CACHE)
        .then((cache) => cache.match("/"))
        .then((shell) => shell || networkFirst(event.request, "/"))
    );
    return;
  }
  // Hashed build files never change: serve them from cache first, but only complete copies.
  if (url.pathname.startsWith("/assets/")) {
    event.respondWith(serveAsset(event.request, url.pathname));
    return;
  }
  event.respondWith(networkFirst(event.request));
});

self.addEventListener("message", (event) => {
  const data = event.data;
  if (data && data.type === "version" && event.ports && event.ports[0]) {
    event.ports[0].postMessage({ version: VERSION, build: BUILD });
    return;
  }
  if (data && data.type === "repair-cache") {
    // Sent by the boot watchdog in index.html after the app failed to start.
    const reply = (result) => { if (event.ports && event.ports[0]) event.ports[0].postMessage(result); };
    event.waitUntil(repairBuildCache()
      .then((repaired) => reply({ ok: true, repaired }))
      .catch(() => reply({ ok: false })));
    return;
  }
  if (data && data.type === "close-item-notifications" && typeof data.item_id === "string") {
    const prefix = `item:${data.item_id}:`;
    event.waitUntil(
      self.registration.getNotifications().then((list) =>
        list.filter((n) => (n.tag || "").startsWith(prefix)).forEach((n) => n.close())
      )
    );
    return;
  }
  if (!data || data.type !== "notify") return;
  event.waitUntil(
    self.registration.showNotification(data.title || "یادآوری", {
      body: data.body || "",
      tag: data.tag || "workgraph",
      renotify: false,
      lang: "fa",
      dir: "rtl",
      icon: "/icon-192.png?v=lift-c3-2",
      silent: Boolean(data.silent),
      data: deliveryData(data),
    })
  );
});

self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch {
    data = { body: event.data ? event.data.text() : "" };
  }
  event.waitUntil(
    self.registration.showNotification(data.title || "یادآوری", notificationOptions(data)).then(async () => {
      // The app is open: it also shows the quick card in place. The system notification stays,
      // because iOS revokes push for workers that skip it; the app closes it once answered.
      if (typeof data.action_token !== "string") return;
      const clients = await self.clients.matchAll({ type: "window" });
      clients.forEach((client) => client.postMessage({ type: "push-reminder", token: data.action_token }));
    })
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  if (event.action && ITEM_ACTIONS.has(event.action) && event.notification.data?.action_token) {
    event.waitUntil(actOnItem(event.notification, event.action));
    return;
  }
  const target = safeTarget(event.notification);
  event.waitUntil(openFromNotification(target));
});

/**
 * Bring the app up on what the notification was about (quick card, item, morning/night sheet).
 *
 * client.navigate() used to do this. On iPhone and in a suspended window it often failed and
 * only focused the app, so the tap seemed to do nothing. Now the target is (1) left in the
 * meta cache, which the app reads whenever it becomes visible, and (2) posted to open windows.
 * The app consumes it once. With no window open, the app starts at the target URL itself.
 */
async function openFromNotification(target) {
  try {
    const meta = await caches.open(META_CACHE);
    await meta.put(PENDING_OPEN_KEY, new Response(JSON.stringify({ target, at: Date.now() })));
  } catch {
    /* the posted message below still carries it */
  }
  const clients = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
  const client = clients.find((c) => c.visibilityState === "visible") || clients[0];
  if (client) {
    client.postMessage({ type: "open-from-push", target });
    try {
      return await client.focus();
    } catch {
      /* fall through to a new window */
    }
  }
  if (self.clients.openWindow) return self.clients.openWindow(target);
  return undefined;
}

self.addEventListener("pushsubscriptionchange", (event) => {
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((clients) => {
      clients.forEach((client) => client.postMessage({ type: "push-subscription-changed" }));
    })
  );
});
