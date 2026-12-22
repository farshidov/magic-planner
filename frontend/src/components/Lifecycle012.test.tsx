import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import "@testing-library/jest-dom/vitest";
import { api } from "../api";
import type { RoutineStrip, WorkItem } from "../types";
import { CalendarView } from "./CalendarView";
import { TreeView } from "./TreeView";
import { ItemSheet } from "./ItemSheet";
import { RoutineStripRow } from "./RoutineStrip";
import { TodaySummaryCard } from "./TodaySummaryCard";

const base = {
  id: "t1", title: "به‌روزرسانی آگهی", body: "", parent_id: "init", okr_level: "task", is_project: false,
  status: "dropped", due_on: null, defer_on: null, start_on: null, end_on: null, remind_time: null,
  jalali_due: { iso: null, pretty: null }, jalali_defer: { iso: null, pretty: null },
  jalali_start: { iso: null, pretty: null }, jalali_end: { iso: null, pretty: null },
  theme: "", priority: "", okr_status: "", urgency: 1, importance: 1, estimated_minutes: null,
  metric_target: null, metric_current: null, metric_unit: "", metric_current_changed_at: null,
  user_pin_rank: null, recurrence: "none", recurrence_anchor: null,
  created_at: "2026-12-01T08:00:00Z", updated_at: "2026-12-14T08:00:00Z", today_kind: "action", score: 0, children_count: 0,
} as WorkItem;

afterEach(() => { cleanup(); vi.restoreAllMocks(); window.localStorage.clear(); });

describe("Today summary", () => {
  it("states progress in words and remembers the compact choice", () => {
    render(<TodaySummaryCard summary={{ done: 2, open: 5, overdue: 2, total: 7 }} />);
    const ring = screen.getByRole("progressbar", { name: "پیشرفت امروز" });
    expect(ring).toHaveAttribute("aria-valuetext", "۲ از ۷");
    expect(screen.getByText("۲ کار عقب‌افتاده")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "نمای فشرده" }));
    expect(window.localStorage.getItem("wg.today.compact")).toBe("1");
    expect(screen.getByRole("button", { name: "نمای کامل" })).toBeInTheDocument();
  });

  it("shows no percentage when there is no work", () => {
    const { container } = render(<TodaySummaryCard summary={{ done: 0, open: 0, overdue: 0, total: 0 }} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("Calendar modes", () => {
  const done = { ...base, id: "d1", title: "پرداخت قبض", status: "done", due_on: "2026-12-13", completed_at: "2026-12-14T05:12:00Z" } as WorkItem;
  const grid = {
    year: 1405, month: 9, today: "1405-09-24",
    cells: [
      { gregorian: "2026-12-13", jalali: "1405-09-22", day: 22, count: 1, open_count: 0, done_count: 1, items: [done], done_items: [],
        stats: { on_time: 0, late: 1, open: 0, missed: 0, stopped: 0, unknown: 0, done: 0 } },
      { gregorian: "2026-12-14", jalali: "1405-09-23", day: 23, count: 0, open_count: 0, done_count: 0, items: [], done_items: [done],
        stats: { on_time: 0, late: 0, open: 0, missed: 0, stopped: 0, unknown: 0, done: 1 } },
      { gregorian: "2026-12-15", jalali: "1405-09-24", day: 24, count: 0, open_count: 0, done_count: 0, items: [], done_items: [],
        stats: { on_time: 0, late: 0, open: 0, missed: 0, stopped: 0, unknown: 0, done: 0 } },
    ],
  };

  it("counts deadlines and completions on their own days and keeps the selection on toggle", async () => {
    vi.spyOn(api, "calendar").mockResolvedValue(grid as never);
    render(<CalendarView todayIso="2026-12-15" items={[]} reminders={[]} onOpen={() => {}} onSelectDay={() => {}} />);
    const late = await screen.findByRole("button", { name: /^۲۲ آذر ۱۴۰۵، ۱ سررسید، ۰ به‌موقع، ۱ خارج از موعد/ });
    fireEvent.click(late);
    expect(screen.getByRole("region", { name: "سررسیدهای این روز" })).toHaveTextContent("دیرتر از موعد");
    fireEvent.click(screen.getByRole("button", { name: "انجام‌شده‌ها" }));
    expect(screen.getByRole("button", { name: /^۲۲ آذر/ })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: /^۲۳ آذر ۱۴۰۵، ۱ کار انجام شد/ })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "انجام‌شده‌های این روز" })).toHaveTextContent("در این روز کاری انجام نشده است.");
  });
});

describe("Routine history", () => {
  it("names every day state in text, oldest first in the RTL flow", () => {
    const strip: RoutineStrip = {
      series_id: "s", item_id: "t1", parent_id: null, title: "تمرین زبان", cadence: "daily", ended: false, on_time: 2, eligible: 3,
      days: [
        { date: "2026-12-12", state: "done" }, { date: "2026-12-13", state: "missed" },
        { date: "2026-12-14", state: "paused" }, { date: "2026-12-15", state: "pending" },
      ],
    };
    render(<RoutineStripRow strip={strip} />);
    const days = within(screen.getByRole("list", { name: /تمرین زبان/ })).getAllByRole("listitem");
    expect(days.map((d) => d.getAttribute("aria-label"))).toEqual([
      "۲۱ آذر ۱۴۰۵: به‌موقع انجام شد", "۲۲ آذر ۱۴۰۵: از دست رفت", "۲۳ آذر ۱۴۰۵: موقتاً متوقف", "۲۴ آذر ۱۴۰۵: امروز، هنوز باز",
    ]);
    expect(screen.getByText("۲ از ۳ به‌موقع، ۱ از دست رفته")).toBeInTheDocument();
  });
});

describe("Routine completion in the item sheet", () => {
  const renderSheet = (item: WorkItem, onCheckIn = vi.fn(async () => ({ pending: true as const }))) => {
    const onPatch = vi.fn(async () => undefined);
    render(
      <QueryClientProvider client={new QueryClient()}>
        <ItemSheet item={item} todayIso="2026-12-15" offline={false} onClose={() => {}} onPatch={onPatch}
          onCheckIn={onCheckIn} onMetric={() => {}} onDelete={vi.fn(async () => {})} />
      </QueryClientProvider>,
    );
    return onPatch;
  };

  it.each([["فقط این نوبت", "early"], ["انجام شد و پایان تکرار", "finish"]])("completes future work in place via %s", (choice, action) => {
    const checkIn = vi.fn(async () => ({ pending: true as const }));
    renderSheet({ ...base, status: "not_started", recurrence: "daily", due_on: "2026-12-16", completion_available_on: "2026-12-16" }, checkIn);
    fireEvent.click(screen.getByRole("button", { name: "انجام شده" }));
    expect(checkIn).not.toHaveBeenCalled();
    expect(screen.getByText(/نوبت ۲۵ آذر/)).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: new RegExp(choice) }));
    expect(checkIn).toHaveBeenCalledWith("t1", expect.objectContaining({ result: "done", routine_action: action }));
  });

  it("can turn off repeat without deleting or completing the task", () => {
    const patch = renderSheet({ ...base, status: "in_progress", recurrence: "weekly" });
    fireEvent.click(screen.getByRole("button", { name: "یک‌بار" }));
    expect(patch).toHaveBeenCalledWith("t1", { recurrence: "none" });
  });

  it("allows a weekly task on its first eligible day and shows the actual API error", async () => {
    const checkIn = vi.fn(async () => ({ pending: true as const })).mockRejectedValueOnce(new Error("این کار هم‌زمان تغییر کرده است."));
    renderSheet({ ...base, status: "in_progress", recurrence: "weekly", due_on: "2026-12-21", completion_available_on: "2026-12-15" }, checkIn);
    const done = screen.getByRole("button", { name: "انجام شده" });
    fireEvent.click(done);
    fireEvent.click(screen.getByRole("button", { name: /فقط این نوبت/ }));
    expect(checkIn).toHaveBeenCalledTimes(1);
    expect(await screen.findByRole("alert")).toHaveTextContent("این کار هم‌زمان تغییر کرده است.");
    expect(done).toBeEnabled();
  });

  it("an ended routine has no live status controls, only an explicit restart", () => {
    const onPatch = renderSheet({ ...base, routine_state: "ended", recurrence_stop_reason: "initiative_completed", recurrence_stopped_from: "daily" });
    expect(screen.getByText("تکرار پایان یافت")).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "وضعیت" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "افزودن یادآوری" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "شروع دوبارهٔ تکرار" }));
    expect(onPatch).toHaveBeenCalledWith("t1", { restart_routine: true });
  });

  it("a paused routine keeps its cadence and offers no restart", () => {
    renderSheet({ ...base, status: "in_progress", recurrence: "daily", routine_state: "paused" });
    expect(screen.getByText("تکرار موقتاً متوقف است")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "شروع دوبارهٔ تکرار" })).not.toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "وضعیت" })).not.toBeInTheDocument();
  });
});

describe("independent projects and routines", () => {
  it("creates a project without a parent, then a weekly task from the separate routine list", async () => {
    const create = vi.fn(async () => undefined);
    render(<TreeView items={[]} onOpen={vi.fn()} onMetric={vi.fn()} onCreate={create} onReparent={vi.fn()} onProposeAttach={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: /پروژهٔ مستقل/ }));
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "فروش لپتاپ" } });
    fireEvent.click(screen.getByRole("button", { name: "افزودن" }));
    expect(create).toHaveBeenCalledWith({ parent_id: null, is_project: true, okr_level: "initiative", title: "فروش لپتاپ" });
    await screen.findByRole("button", { name: "کارهای تکراری", pressed: false });
    await vi.waitFor(() => expect(screen.getByRole("button", { name: "کارهای تکراری" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "کارهای تکراری" }));
    expect(screen.queryByText("درخت هدف‌ها")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "افزودن کار تکراری" }));
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "تمرین" } });
    fireEvent.click(screen.getByRole("button", { name: "هر هفته" }));
    fireEvent.click(screen.getByRole("button", { name: "افزودن" }));
    expect(create).toHaveBeenLastCalledWith({ parent_id: null, recurrence: "weekly", remind_time: null, okr_level: "task", title: "تمرین" });
  });
});
