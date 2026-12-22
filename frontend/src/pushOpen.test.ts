import { describe, expect, it } from "vitest";
import { PENDING_OPEN_MAX_AGE_MS, RESUME_REFRESH_MS, digestFromSearch, localIsoDate, parsePendingOpen, safeAppTarget, shouldRefreshOnResume } from "./pushOpen";

describe("localIsoDate", () => {
  it("reads the day in the account zone, not UTC", () => {
    // 20:49 UTC on 9 Dec is already 10 Dec (00:19) in Tehran.
    const at = new Date("2026-12-09T20:49:00Z");
    expect(localIsoDate("Asia/Tehran", at)).toBe("2026-12-10");
    expect(localIsoDate("UTC", at)).toBe("2026-12-09");
  });
});

describe("shouldRefreshOnResume", () => {
  const base = { shownDay: "2026-12-09", deviceDay: "2026-12-09" };
  it("waits a minute between resume reloads", () => {
    expect(shouldRefreshOnResume({ ...base, lastRefreshAt: 0, now: RESUME_REFRESH_MS - 1 })).toBe(false);
    expect(shouldRefreshOnResume({ ...base, lastRefreshAt: 0, now: RESUME_REFRESH_MS })).toBe(true);
  });
  it("reloads right away once the day moved past the one on screen", () => {
    expect(shouldRefreshOnResume({ shownDay: "2026-12-09", deviceDay: "2026-12-10", lastRefreshAt: 0, now: 10_000 })).toBe(true);
  });
  it("ignores a device clock that runs behind the server's day", () => {
    expect(shouldRefreshOnResume({ shownDay: "2026-12-10", deviceDay: "2026-12-09", lastRefreshAt: 0, now: 10_000 })).toBe(false);
  });
});

describe("pending notification taps", () => {
  it("accepts a fresh same-origin target only", () => {
    const now = 1_000_000;
    expect(parsePendingOpen({ target: "/?summary=morning", at: now - 1000 }, now)).toBe("/?summary=morning");
    expect(parsePendingOpen({ target: "/#remind=abc", at: now }, now)).toBe("/#remind=abc");
    expect(parsePendingOpen({ target: "/?summary=night", at: now - PENDING_OPEN_MAX_AGE_MS - 1 }, now)).toBeNull();
    expect(parsePendingOpen({ target: "https://evil.example/", at: now }, now)).toBeNull();
    expect(parsePendingOpen({ target: "//evil.example/", at: now }, now)).toBeNull();
    expect(parsePendingOpen(null, now)).toBeNull();
  });
  it("normalises app targets", () => {
    expect(safeAppTarget("/?item=1#x")).toBe("/?item=1#x");
    expect(safeAppTarget(42)).toBeNull();
  });
});

describe("digestFromSearch", () => {
  it("reads the summary kind from the notification link", () => {
    expect(digestFromSearch("?tab=today&day=2026-12-10&summary=morning")).toBe("morning");
    expect(digestFromSearch("?summary=night")).toBe("night");
    expect(digestFromSearch("?summary=other")).toBeNull();
    expect(digestFromSearch("")).toBeNull();
  });
});
