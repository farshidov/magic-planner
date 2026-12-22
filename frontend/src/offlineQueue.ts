import type { WorkItem } from "./types";

export type OfflineOperationKind = "capture" | "checkin" | "patch" | "primary_focus" | "commitment";
export type OfflineOperationStatus = "pending" | "rejected" | "conflicted" | "synced";

export interface OfflineOperation {
  schema_version: 2;
  operation_id: string;
  workspace_id: string;
  kind: OfflineOperationKind;
  target_id: string | null;
  local_ref: string | null;
  payload: Record<string, unknown>;
  expected_revision: string | null;
  client_at: string;
  status: OfflineOperationStatus;
  error_code?: string;
  error_message?: string;
}

export interface CachedToday {
  saved_at: string;
  today: {
    items: WorkItem[];
    empty_copy: string;
    cta_tree: string;
    cta_inbox: string;
    jalali_today: string;
    today: string;
    summary?: import("./types").TodaySummary;
  };
  simplified_shell?: boolean;
  weekly_planning?: boolean;
  today_primary_focus?: boolean;
  planning_today?: import("./api").PlanningTodaySnapshot;
  primary_focus?: import("./api").PrimaryFocusSnapshot;
  objectives?: WorkItem[];
}

const ACCOUNT_PREFIX = "wg_offline_ops_v2:";
const TODAY_PREFIX = "wg_today_cache_v1:";
const IDENTITY_PREFIX = "wg_offline_workspace:";
const LEGACY_CAPTURE_KEY = "wg_offline_queue";
const DONE_LIMIT = 30;
const PENDING_LIMIT = 200;

function uuid() {
  return crypto.randomUUID();
}

export function accessTokenAccountId(token: string | null): string | null {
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

function operationsKey(accountId: string) { return `${ACCOUNT_PREFIX}${accountId}`; }
function todayKey(accountId: string) { return `${TODAY_PREFIX}${accountId}`; }
function identityKey(accountId: string) { return `${IDENTITY_PREFIX}${accountId}`; }

export function saveOfflineIdentity(accountId: string | number, workspaceId: string) {
  localStorage.setItem(identityKey(String(accountId)), workspaceId);
}

export function offlineWorkspaceId(accountId: string | null): string | null {
  if (!accountId) return null;
  return localStorage.getItem(identityKey(accountId));
}

function operationKey(accountId: string, operationId: string) {
  return `${operationsKey(accountId)}:${operationId}`;
}

function operationKeys(accountId: string) {
  const prefix = `${operationsKey(accountId)}:`;
  return Object.keys(localStorage).filter((key) => key.startsWith(prefix));
}

function validOperation(row: unknown): row is OfflineOperation {
  if (!row || typeof row !== "object") return false;
  const operation = row as OfflineOperation;
  return operation.schema_version === 2 &&
    typeof operation.operation_id === "string" && typeof operation.workspace_id === "string" &&
    ["capture", "checkin", "patch", "primary_focus", "commitment"].includes(operation.kind) &&
    Boolean(operation.payload && typeof operation.payload === "object" && !Array.isArray(operation.payload)) &&
    ["pending", "rejected", "conflicted", "synced"].includes(operation.status) && typeof operation.client_at === "string";
}

function readStoredJson(key: string) {
  try { return JSON.parse(localStorage.getItem(key) || "null") as unknown; }
  catch { return null; }
}

export function readOfflineOperations(accountId: string | null): OfflineOperation[] {
  if (!accountId) return [];
  const previous = readStoredJson(operationsKey(accountId));
  const rows = new Map<string, OfflineOperation>(
    Array.isArray(previous) ? previous.filter(validOperation).map((row) => [row.operation_id, row]) : [],
  );
  for (const key of operationKeys(accountId)) {
    const row = readStoredJson(key);
    if (validOperation(row)) rows.set(row.operation_id, row);
    else if (row === false) rows.delete(key.slice(operationsKey(accountId).length + 1));
  }
  return [...rows.values()].sort((a, b) => a.client_at.localeCompare(b.client_at));
}

function storeOperation(accountId: string, row: OfflineOperation) {
  localStorage.setItem(operationKey(accountId, row.operation_id), JSON.stringify(row));
}

export function queueOfflineOperation(
  accountId: string,
  workspaceId: string,
  operation: Omit<OfflineOperation, "schema_version" | "operation_id" | "workspace_id" | "client_at" | "status"> & { operation_id?: string },
): OfflineOperation {
  const existing = readOfflineOperations(accountId).find((row) => row.operation_id === operation.operation_id);
  if (existing) {
    if (existing.workspace_id !== workspaceId || existing.kind !== operation.kind) throw new Error("Offline operation identity collision");
    return existing;
  }
  if (readOfflineOperations(accountId).filter((row) => row.status !== "synced").length >= PENDING_LIMIT) {
    throw new Error("Offline operation queue is full");
  }
  const row: OfflineOperation = {
    ...operation,
    schema_version: 2,
    operation_id: operation.operation_id || uuid(),
    workspace_id: workspaceId,
    client_at: new Date().toISOString(),
    status: "pending",
  };
  storeOperation(accountId, row);
  return row;
}

export function updateOfflineOperation(accountId: string, operationId: string, patch: Partial<OfflineOperation>) {
  const current = readOfflineOperations(accountId).find((row) => row.operation_id === operationId);
  if (!current) return;
  storeOperation(accountId, { ...current, ...patch });
  if (patch.status === "synced") {
    const completed = readOfflineOperations(accountId).filter((row) => row.status === "synced");
    completed.slice(0, -DONE_LIMIT).forEach((row) => discardOfflineOperation(accountId, row.operation_id));
  }
}

export function discardOfflineOperation(accountId: string, operationId: string) {
  const key = operationKey(accountId, operationId);
  const previous = readStoredJson(operationsKey(accountId));
  if (Array.isArray(previous) && previous.some((row) => validOperation(row) && row.operation_id === operationId)) {
    localStorage.setItem(key, "false");
  } else {
    localStorage.removeItem(key);
  }
}

export function clearOfflineAccount(accountId: string | null) {
  if (!accountId) return;
  localStorage.removeItem(operationsKey(accountId));
  operationKeys(accountId).forEach((key) => localStorage.removeItem(key));
  localStorage.removeItem(todayKey(accountId));
}

export function saveCachedToday(accountId: string, today: CachedToday["today"], extra: Pick<CachedToday, "simplified_shell" | "weekly_planning" | "today_primary_focus" | "planning_today" | "primary_focus" | "objectives"> = {}, refreshTimestamp = true) {
  try {
    const previous = readCachedToday(accountId);
    localStorage.setItem(todayKey(accountId), JSON.stringify({
      saved_at: refreshTimestamp ? new Date().toISOString() : previous?.saved_at || new Date().toISOString(), today,
      weekly_planning: extra.weekly_planning ?? previous?.weekly_planning,
      simplified_shell: extra.simplified_shell ?? previous?.simplified_shell,
      today_primary_focus: extra.today_primary_focus ?? previous?.today_primary_focus,
      planning_today: extra.planning_today ?? previous?.planning_today,
      primary_focus: extra.primary_focus ?? previous?.primary_focus,
      objectives: extra.objectives ?? previous?.objectives,
    } satisfies CachedToday));
  } catch { /* storage quota is best-effort */ }
}

export function readCachedToday(accountId: string | null): CachedToday | null {
  if (!accountId) return null;
  try {
    const value = JSON.parse(localStorage.getItem(todayKey(accountId)) || "null") as CachedToday | null;
    return value && typeof value.saved_at === "string" && value.today && Array.isArray(value.today.items) ? value : null;
  } catch { return null; }
}

export function readLegacyCaptures(): Array<{ title: string; key: string }> {
  try {
    const raw = JSON.parse(localStorage.getItem(LEGACY_CAPTURE_KEY) || "[]") as Array<{ title?: unknown; key?: unknown }>;
    return Array.isArray(raw) ? raw.filter((row) => typeof row?.title === "string" && row.title.trim()).map((row) => ({ title: String(row.title), key: typeof row.key === "string" ? row.key : uuid() })) : [];
  } catch { return []; }
}

export function clearLegacyCaptures() { localStorage.removeItem(LEGACY_CAPTURE_KEY); }

export async function withOfflineReplayLock<T>(accountId: string, run: () => Promise<T>): Promise<T | undefined> {
  const locks = typeof navigator === "undefined" ? undefined : navigator.locks;
  if (locks?.request) {
    return locks.request(`workgraph-offline-sync:${accountId}`, { ifAvailable: true }, (lock) => lock ? run() : undefined);
  }
  const key = `wg_offline_lock:${accountId}`;
  const owner = uuid();
  const now = Date.now();
  try {
    const current = JSON.parse(localStorage.getItem(key) || "null") as { owner?: string; until?: number } | null;
    if (current?.until && current.until > now) return undefined;
    localStorage.setItem(key, JSON.stringify({ owner, until: now + 30_000 }));
    if ((JSON.parse(localStorage.getItem(key) || "null") as { owner?: string } | null)?.owner !== owner) return undefined;
    const heartbeat = window.setInterval(() => {
      const currentLock = JSON.parse(localStorage.getItem(key) || "null") as { owner?: string } | null;
      if (currentLock?.owner === owner) localStorage.setItem(key, JSON.stringify({ owner, until: Date.now() + 30_000 }));
    }, 10_000);
    try { return await run(); } finally { window.clearInterval(heartbeat); }
  } finally {
    const current = JSON.parse(localStorage.getItem(key) || "null") as { owner?: string } | null;
    if (current?.owner === owner) localStorage.removeItem(key);
  }
}
