import { afterEach, expect, it } from "vitest";
import { accountTimeZone, formatInstant, isValidTimeZone, searchTimeZones, setAccountTimeZone, zoneClock, zoneLabel, zoneOffsetLabel } from "./timezone";

afterEach(() => setAccountTimeZone("Asia/Tehran"));

const AT = new Date("2026-01-01T02:00:00Z");

it("defaults to Tehran and rejects unknown zones", () => {
  setAccountTimeZone("Mars/Olympus");
  expect(accountTimeZone()).toBe("Asia/Tehran");
  expect(isValidTimeZone("America/Toronto")).toBe(true);
  expect(isValidTimeZone("")).toBe(false);
});

it("prints instants in the account zone, not the phone's", () => {
  setAccountTimeZone("America/Los_Angeles");
  const la = formatInstant(AT, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  setAccountTimeZone("Asia/Tehran");
  const tehran = formatInstant(AT, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  expect(la).toBe("۱۸:۰۰");
  expect(tehran).toBe("۰۵:۳۰");
});

it("labels offsets and clocks per zone", () => {
  expect(zoneOffsetLabel("Asia/Tehran", AT)).toBe("UTC+۳:۳۰");
  expect(zoneOffsetLabel("America/New_York", AT)).toBe("UTC-۵:۰۰");
  expect(zoneOffsetLabel("UTC", AT)).toBe("UTC+۰:۰۰");
  expect(zoneClock("Asia/Tokyo", AT)).toBe("۱۱:۰۰");
});

it("searches by Persian name, city and id", () => {
  expect(searchTimeZones("لندن")).toContain("Europe/London");
  expect(searchTimeZones("toronto")).toContain("America/Toronto");
  expect(searchTimeZones("los angeles")).toContain("America/Los_Angeles");
  expect(searchTimeZones("")[0]).toBe("Asia/Tehran");
  expect(zoneLabel("Asia/Ho_Chi_Minh")).toBe("Ho Chi Minh");
});
