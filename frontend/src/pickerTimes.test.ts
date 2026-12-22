import { describe, expect, it } from "vitest";
import { defaultDraft, minutesNow, relativeOptions } from "./pickerTimes";
import { dateShortcuts, weekdayName } from "./components/JalaliDatePicker";

describe("time picker options", () => {
  it("rounds 'in N minutes' up to 5 and drops those past midnight", () => {
    expect(relativeOptions(10 * 60 + 2).map((o) => o.value)).toEqual(["10:20", "10:35", "11:05", "13:05"]);
    expect(relativeOptions(23 * 60 + 20).map((o) => o.value)).toEqual(["23:35", "23:50"]);
  });
  it("starts a fresh picker at the next whole hour", () => {
    expect(defaultDraft(0 * 60 + 40)).toBe("01:00");
    expect(defaultDraft(23 * 60 + 30)).toBe("23:00");
  });
  it("reads the clock in the account zone", () => {
    expect(minutesNow("Asia/Tehran", new Date("2026-12-09T20:53:00Z"))).toBe(0 * 60 + 23);
  });
});

describe("date shortcuts", () => {
  it("offers today, tomorrow, end of week and next week with weekday names", () => {
    // 2026-12-09 is a Wednesday (چهارشنبه); Friday is 2026-12-11.
    expect(dateShortcuts("2026-12-09").map((s) => s.iso)).toEqual(["2026-12-09", "2026-12-10", "2026-12-11", "2026-12-16"]);
    expect(weekdayName("2026-12-09")).toBe("چهارشنبه");
  });
  it("skips end of week when it is today or tomorrow", () => {
    expect(dateShortcuts("2026-12-10").map((s) => s.label)).toEqual(["امروز", "فردا", "هفتهٔ بعد"]);
  });
});
