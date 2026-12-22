import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { WorkItem } from "../types";
import { DigestSheet, digestRows } from "./DigestSheet";

function item(id: string, title: string, overrides: Partial<WorkItem> = {}): WorkItem {
  return {
    id, title, body: "", parent_id: null, okr_level: "task", is_project: false, status: "in_progress",
    due_on: "2026-12-10", defer_on: null, start_on: null, end_on: null, remind_time: null,
    jalali_due: { iso: "2026-12-10", pretty: "۱۹ آذر" }, jalali_defer: { iso: null, pretty: null },
    jalali_start: { iso: null, pretty: null }, jalali_end: { iso: null, pretty: null },
    theme: "", priority: "", okr_status: "active", urgency: "low", importance: "low", estimated_minutes: null,
    metric_target: null, metric_current: null, metric_unit: "", metric_current_changed_at: null,
    user_pin_rank: null, recurrence: "none", recurrence_anchor: null, created_at: "", updated_at: "r1",
    today_kind: "action", score: 0, children_count: 0,
    ...overrides,
  } as WorkItem;
}

const today = "2026-12-10";
const rows = [
  item("a", "فروش لپتاپ", { due_on: "2026-12-08", jalali_due: { iso: "2026-12-08", pretty: "۱۷ آذر" } }),
  item("b", "تست سایت"),
  item("c", "کار فردا", { due_on: "2026-12-11" }),
  item("d", "تمام‌شده", { status: "done" }),
];

function renderSheet(kind: "morning" | "night") {
  const props = {
    kind, items: rows, todayIso: today, jalaliToday: "۱۹ آذر ۱۴۰۵",
    onClose: vi.fn(), onOpen: vi.fn(), onDone: vi.fn(), onDefer: vi.fn(), onDeferAll: vi.fn(),
  };
  render(<DigestSheet {...props} />);
  return props;
}

describe("DigestSheet", () => {
  afterEach(cleanup);

  it("morning lists open work; night lists only what was due by today", () => {
    expect(digestRows("morning", rows, today).map((r) => r.id)).toEqual(["a", "b", "c"]);
    expect(digestRows("night", rows, today).map((r) => r.id)).toEqual(["a", "b"]);
  });

  it("morning tap asks which to start and acts on a row", () => {
    const props = renderSheet("morning");
    expect(screen.getByText(/با کدام شروع می‌کنید/)).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole("button", { name: /انجام شد/ })[0]);
    expect(props.onDone).toHaveBeenCalledWith(rows[0]);
    expect(screen.getByText(/۲ کار باز دارید/)).toBeInTheDocument();
    fireEvent.click(screen.getByText("تست سایت"));
    expect(props.onOpen).toHaveBeenCalledWith(rows[1]);
  });

  it("night tap moves everything left to tomorrow in one go", () => {
    const props = renderSheet("night");
    expect(screen.getAllByTestId("digest-row")).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: "همه برای فردا" }));
    expect(props.onDeferAll).toHaveBeenCalledWith([rows[0], rows[1]]);
    expect(screen.getByText(/روز بسته شد/)).toBeInTheDocument();
  });
});
