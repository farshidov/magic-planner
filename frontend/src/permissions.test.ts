import { afterEach, describe, expect, it, vi } from "vitest";
import { notifyUser } from "./permissions";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("notification payloads", () => {
  it("passes delivery identity and same-origin target to the service worker", async () => {
    const postMessage = vi.fn();
    Object.defineProperty(navigator, "serviceWorker", {
      configurable: true,
      value: { ready: Promise.resolve({ active: { postMessage } }) },
    });
    vi.stubGlobal("Notification", { permission: "granted" });
    await expect(notifyUser({
      title: "مرور صبح",
      body: "سه کار",
      url: "/?tab=today",
      delivery_id: "00000000-0000-0000-0000-000000000001",
      delivery_kind: "morning_digest",
      local_date: "2026-11-16",
    })).resolves.toBe(true);
    expect(postMessage).toHaveBeenCalledWith(expect.objectContaining({
      type: "notify",
      url: "/?tab=today",
      delivery_id: "00000000-0000-0000-0000-000000000001",
      delivery_kind: "morning_digest",
      local_date: "2026-11-16",
    }));
  });
});
