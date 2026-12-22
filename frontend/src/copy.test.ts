import { describe, expect, it } from "vitest";
import { nextOccurrenceCopy } from "./copy";

describe("nextOccurrenceCopy", () => {
  it("says nothing when no next copy was made", () => {
    expect(nextOccurrenceCopy(null, "2026-12-10")).toBeNull();
    expect(nextOccurrenceCopy(undefined, "2026-12-10")).toBeNull();
  });

  it("names tomorrow and next week in plain words", () => {
    expect(nextOccurrenceCopy("2026-12-11", "2026-12-10")).toBe("نوبت فردا ساخته شد");
    expect(nextOccurrenceCopy("2026-12-17", "2026-12-10")).toBe("نوبت هفتهٔ بعد ساخته شد");
  });

  it("falls back to the Jalali date otherwise", () => {
    expect(nextOccurrenceCopy("2026-12-13", "2026-12-10")).toMatch(/^نوبت بعدی برای .+ ساخته شد$/);
  });
});
