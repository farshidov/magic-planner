import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { PushSubscriptionStatus } from "./api";

vi.mock("./api", () => ({
  api: {
    revokePushSubscription: vi.fn(async () => undefined),
    registerPushSubscription: vi.fn(async () => ({ subscribed: true, daily_enabled: true, device_id: "d" })),
    pushSubscriptionStatus: vi.fn(async () => ({ subscribed: true })),
  },
}));
vi.mock("./permissions", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./permissions")>();
  return {
    ...actual,
    pushSupported: vi.fn(() => true),
    notificationStatus: vi.fn(() => "granted"),
    subscribeForWebPush: vi.fn(async () => ({ device_id: "d", endpoint: "https://fcm.googleapis.com/x", p256dh: "p", auth: "a", browser: "chrome", platform: "android" })),
  };
});

import { api } from "./api";
import * as permissions from "./permissions";
import { pushSyncAction, setPushOptedOut } from "./permissions";
import { syncPushSubscription } from "./pushSync";

const DEVICE = "00000000-0000-4000-8000-000000000001";
const status = (over: Partial<PushSubscriptionStatus> = {}) =>
  ({ available: true, public_key: "BPk", subscribed: true, daily_enabled: true, ...over }) as PushSubscriptionStatus;
const base = { available: true, hasPublicKey: true, serverSubscribed: true, permission: "granted" as const, supported: true, optedOut: false };

describe("pushSyncAction", () => {
  it("subscribes again when permission is granted, even with no browser subscription", () => {
    expect(pushSyncAction(base)).toBe("subscribe");
    // Recovers devices whose server record an older build deleted.
    expect(pushSyncAction({ ...base, serverSubscribed: false })).toBe("subscribe");
  });

  it("revokes only when the permission was denied", () => {
    expect(pushSyncAction({ ...base, permission: "denied" })).toBe("revoke");
    expect(pushSyncAction({ ...base, permission: "denied", serverSubscribed: false })).toBe("none");
    expect(pushSyncAction({ ...base, permission: "default" })).toBe("none");
  });

  it("leaves the server alone when this browser can't do push or the user opted out", () => {
    expect(pushSyncAction({ ...base, supported: false })).toBe("none");
    expect(pushSyncAction({ ...base, optedOut: true })).toBe("none");
    expect(pushSyncAction({ ...base, available: false })).toBe("none");
    expect(pushSyncAction({ ...base, hasPublicKey: false })).toBe("none");
  });
});

describe("syncPushSubscription", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
  });
  afterEach(() => {
    vi.mocked(permissions.notificationStatus).mockReturnValue("granted");
  });

  it("re-subscribes and registers instead of deleting the server record", async () => {
    await expect(syncPushSubscription(status(), DEVICE)).resolves.toEqual({ subscribed: true });
    expect(permissions.subscribeForWebPush).toHaveBeenCalledWith("BPk", DEVICE);
    expect(api.registerPushSubscription).toHaveBeenCalledOnce();
    expect(api.revokePushSubscription).not.toHaveBeenCalled();
  });

  it("does not revoke when re-subscribing fails", async () => {
    vi.mocked(permissions.subscribeForWebPush).mockRejectedValueOnce(new Error("gesture required"));
    await expect(syncPushSubscription(status(), DEVICE)).rejects.toThrow("gesture required");
    expect(api.revokePushSubscription).not.toHaveBeenCalled();
  });

  it("revokes when the user denied notifications", async () => {
    vi.mocked(permissions.notificationStatus).mockReturnValue("denied");
    await expect(syncPushSubscription(status(), DEVICE)).resolves.toMatchObject({ subscribed: false });
    expect(api.revokePushSubscription).toHaveBeenCalledWith(DEVICE);
  });

  it("respects an opt-out on this device", async () => {
    setPushOptedOut(DEVICE, true);
    await expect(syncPushSubscription(status({ subscribed: false }), DEVICE)).resolves.toBeNull();
    expect(permissions.subscribeForWebPush).not.toHaveBeenCalled();
    setPushOptedOut(DEVICE, false);
    await syncPushSubscription(status({ subscribed: false }), DEVICE);
    expect(permissions.subscribeForWebPush).toHaveBeenCalledOnce();
  });
});
