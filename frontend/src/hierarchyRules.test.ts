import { describe, expect, it } from "vitest";
import { canAttach, gapLevels, wouldCycle } from "./hierarchyRules";
import type { WorkItem } from "./types";

describe("hierarchy", () => {
  it("allows a task under an initiative and as an orphan", () => {
    expect(canAttach("task", "initiative")).toBe(true);
    expect(canAttach("task", null)).toBe(true);
    expect(canAttach("task", "objective")).toBe(false);
  });

  it("names the missing layers for a gap drop", () => {
    expect(gapLevels("task", "objective")).toEqual(["key_result", "initiative"]);
  });

  it("detects a parent cycle", () => {
    const byId = new Map<string, WorkItem>([
      ["a", { id: "a", parent_id: null } as WorkItem],
      ["b", { id: "b", parent_id: "a" } as WorkItem],
    ]);
    expect(wouldCycle(byId, "a", "b")).toBe(true);
    expect(wouldCycle(byId, "b", "a")).toBe(false);
  });
});
