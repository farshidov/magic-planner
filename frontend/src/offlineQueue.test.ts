import { beforeEach, describe, expect, it } from "vitest";
import {
  accessTokenAccountId,
  clearLegacyCaptures,
  discardOfflineOperation,
  queueOfflineOperation,
  readCachedToday,
  readLegacyCaptures,
  readOfflineOperations,
  saveCachedToday,
  saveOfflineIdentity,
  updateOfflineOperation,
  withOfflineReplayLock,
} from "./offlineQueue";

describe("account-scoped offline operation queue", () => {
  beforeEach(() => localStorage.clear());

  const queue = (accountId: string, workspaceId: string, kind: "capture" | "patch" = "patch", operationId?: string) =>
    queueOfflineOperation(accountId, workspaceId, {
      operation_id: operationId,
      kind,
      target_id: kind === "capture" ? null : "server-item-1",
      local_ref: kind === "capture" ? `local:${operationId || "new"}` : null,
      payload: kind === "capture" ? { title: "یادداشت" } : { defer_on: "2026-09-28" },
      expected_revision: kind === "capture" ? null : "2026-09-27T08:00:00Z",
    });

  it("persists a versioned operation identity, target, expected revision, and timestamp", () => {
    const row = queue("account-1", "workspace-1", "patch", "op-stable");
    expect(row).toMatchObject({
      schema_version: 2,
      operation_id: "op-stable",
      workspace_id: "workspace-1",
      target_id: "server-item-1",
      payload: { defer_on: "2026-09-28" },
      expected_revision: "2026-09-27T08:00:00Z",
      status: "pending",
    });
    expect(Date.parse(row.client_at)).not.toBeNaN();
    expect(readOfflineOperations("account-1")[0].operation_id).toBe("op-stable");
  });

  it("isolates operations by account and keeps local capture identity separate", () => {
    const capture = queue("account-1", "workspace-1", "capture", "op-capture");
    queue("account-2", "workspace-2", "patch", "op-other");
    expect(capture.local_ref).toBe("local:op-capture");
    expect(capture.target_id).toBeNull();
    expect(readOfflineOperations("account-1").map((row) => row.operation_id)).toEqual(["op-capture"]);
    expect(readOfflineOperations("account-2").map((row) => row.operation_id)).toEqual(["op-other"]);
    expect(readOfflineOperations("account-3")).toEqual([]);
  });

  it("retains terminal states, supports retry/discard, and preserves the idempotency key", () => {
    const row = queue("account-1", "workspace-1", "patch", "retry-key");
    updateOfflineOperation("account-1", row.operation_id, { status: "conflicted", error_code: "stale_revision" });
    updateOfflineOperation("account-1", row.operation_id, { status: "pending", error_code: undefined });
    expect(readOfflineOperations("account-1")[0]).toMatchObject({ operation_id: "retry-key", status: "pending" });
    updateOfflineOperation("account-1", row.operation_id, { status: "synced" });
    expect(readOfflineOperations("account-1")[0].status).toBe("synced");
    discardOfflineOperation("account-1", row.operation_id);
    expect(readOfflineOperations("account-1")).toEqual([]);
  });

  it("stores Today data and account-to-workspace identity in account-isolated keys", () => {
    const today = {
      items: [], empty_copy: "خالی", cta_tree: "درخت", cta_inbox: "ورودی", jalali_today: "امروز", today: "2026-09-27",
    };
    saveCachedToday("account-1", today, { weekly_planning: true });
    saveOfflineIdentity("account-1", "workspace-1");
    expect(readCachedToday("account-1")?.today.today).toBe("2026-09-27");
    expect(readCachedToday("account-2")).toBeNull();
    expect(localStorage.getItem("wg_offline_workspace:account-1")).toBe("workspace-1");
  });

  it("does not associate legacy unscoped captures with an account until explicitly imported", () => {
    localStorage.setItem("wg_offline_queue", JSON.stringify([{ title: "کار قدیمی", key: "old-key" }]));
    expect(readLegacyCaptures()).toEqual([{ title: "کار قدیمی", key: "old-key" }]);
    expect(readOfflineOperations("account-1")).toEqual([]);
    clearLegacyCaptures();
    expect(readLegacyCaptures()).toEqual([]);
  });

  it("derives account scope from the signed access-token subject", () => {
    const body = btoa(JSON.stringify({ user_id: 42 })).replace(/=/g, "");
    expect(accessTokenAccountId(`header.${body}.signature`)).toBe("42");
    expect(accessTokenAccountId("bad-token")).toBeNull();
  });

  it("allows only one replay callback to hold the account lock at a time", async () => {
  let release: () => void = () => {};
    const waiting = new Promise<void>((resolve) => { release = resolve; });
    let started = false;
    const first = withOfflineReplayLock("account-1", async () => { started = true; await waiting; return "first"; });
    await Promise.resolve();
    await Promise.resolve();
    expect(started).toBe(true);
    const second = await withOfflineReplayLock("account-1", async () => "second");
    expect(second).toBeUndefined();
    release();
    await expect(first).resolves.toBe("first");
  });
});
