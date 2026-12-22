import { expect, it } from "vitest";
import type { WorkItem } from "../types";
import { sortOpenWork } from "./TreeView";

const row = (id: string, over: Partial<WorkItem>) => ({ id, title: id, due_on: null, urgency: 1, importance: 1, priority: "", created_at: "2026-11-01T00:00:00Z", ...over }) as WorkItem;

it("sorts open orphans by deadline, then urgency, importance and priority; undated last", () => {
  const rows = [
    row("undated-urgent", { urgency: 3 }),
    row("later", { due_on: "2026-12-10" }),
    row("overdue", { due_on: "2026-11-20" }),
    row("soon-important", { due_on: "2026-12-01", importance: 3 }),
    row("soon", { due_on: "2026-12-01" }),
    row("undated-critical-project", { priority: "critical" }),
    row("undated", {}),
  ];
  expect(sortOpenWork(rows).map((item) => item.id)).toEqual([
    "overdue", "soon-important", "soon", "later", "undated-urgent", "undated-critical-project", "undated",
  ]);
});
