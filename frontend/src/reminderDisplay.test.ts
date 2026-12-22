import { describe, expect, it } from "vitest";
import { instantHm, reminderDisplay, reminderLabel } from "./reminderDisplay";

describe("reminderDisplay", () => {
  it("shows a pending snooze instead of the item's own hour", () => {
    // 20:53 UTC is 00:23 in Tehran.
    const shown = reminderDisplay({ remind_time: "00:11:00", snoozed_until: "2026-12-09T20:53:00Z" }, "Asia/Tehran");
    expect(shown).toEqual({ time: "00:23", snoozed: true });
    expect(reminderLabel(shown)).toBe("00:23 · تعویق");
  });
  it("falls back to the item's hour, or nothing", () => {
    expect(reminderDisplay({ remind_time: "10:30:00", snoozed_until: null })).toEqual({ time: "10:30", snoozed: false });
    expect(reminderDisplay({ remind_time: null })).toBeNull();
    expect(instantHm("not a date")).toBeNull();
  });
});
