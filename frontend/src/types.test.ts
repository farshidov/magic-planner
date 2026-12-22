import { describe, expect, it } from "vitest";
import { isSimpleCapture } from "./types";

describe("isSimpleCapture", () => {
  it("treats a task as an immediate write", () => {
    expect(isSimpleCapture({ okr_level: "task" })).toBe(true);
    expect(isSimpleCapture({})).toBe(true);
  });

  it("requires confirmation for inferred semantic changes", () => {
    for (const proposal of [{ importance: 3 }, { urgency: 3 }, { parent_id: "parent" }, { status: "done" }, { recurrence: "weekly" }, { metric_current: 5 }, { defer_on: "2026-11-14" }, { start_on: "2026-11-13" }, { end_on: "2026-11-20" }, { metric_unit: "نفر" }, { estimated_minutes: 30 }, { user_pin_rank: 1 }, { body: "جزئیات" }]) {
      expect(isSimpleCapture({ okr_level: "task", ...proposal })).toBe(false);
    }
  });

  it("keeps structural and memory drafts on the confirm sheet", () => {
    expect(isSimpleCapture({ okr_level: "objective" })).toBe(false);
    expect(isSimpleCapture({ action: "memory" })).toBe(false);
    expect(isSimpleCapture({ action: "set_current", okr_level: "task" })).toBe(false);
  });
});
