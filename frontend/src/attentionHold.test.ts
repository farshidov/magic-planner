import { afterEach, describe, expect, it, vi } from "vitest";
import { PENDING_ATTENTION_MAX_AGE_MS, attentionHeld, onAttentionChange, readPendingAttention, savePendingAttention, setAttentionHold } from "./attentionHold";

afterEach(() => {
  setAttentionHold("a", false);
  setAttentionHold("b", false);
  sessionStorage.clear();
});

describe("attention hold", () => {
  it("is held while any key holds it and tells listeners on change only", () => {
    const listener = vi.fn();
    const stop = onAttentionChange(listener);
    setAttentionHold("a", true);
    setAttentionHold("a", true);
    setAttentionHold("b", true);
    expect(attentionHeld()).toBe(true);
    setAttentionHold("a", false);
    expect(attentionHeld()).toBe(true);
    setAttentionHold("b", false);
    expect(attentionHeld()).toBe(false);
    expect(listener).toHaveBeenCalledTimes(4);
    stop();
  });
});

describe("pending attention across a reload", () => {
  it("brings back a fresh reminder card or summary sheet", () => {
    savePendingAttention({ reminderToken: "tok", reminderItemId: "item-1", digest: null }, 1_000);
    expect(readPendingAttention(2_000)).toEqual({ reminderToken: "tok", reminderItemId: "item-1", digest: null });
    savePendingAttention({ digest: "night" }, 1_000);
    expect(readPendingAttention(2_000)).toEqual({ reminderToken: null, reminderItemId: null, digest: "night" });
  });

  it("drops a stale or cleared card", () => {
    savePendingAttention({ reminderToken: "tok" }, 0);
    expect(readPendingAttention(PENDING_ATTENTION_MAX_AGE_MS + 1)).toBeNull();
    savePendingAttention({ reminderToken: "tok" }, 0);
    savePendingAttention(null);
    expect(readPendingAttention(1)).toBeNull();
  });
});
