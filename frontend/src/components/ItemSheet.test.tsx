import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import "@testing-library/jest-dom/vitest";
import { api, type CreateCheckInPayload, type ExecutionMutationResponse } from "../api";
import type { WorkItem } from "../types";
import { ItemSheet } from "./ItemSheet";
import { MetricLoud } from "./MetricLoud";

const task = {
  id: "task-1",
  title: "تکمیل پیش‌نویس برنامه",
  body: "",
  parent_id: "initiative-1",
  okr_level: "task",
  is_project: false,
  status: "in_progress",
  due_on: null,
  defer_on: null,
  start_on: null,
  end_on: null,
  remind_time: null,
  jalali_due: { iso: null, pretty: null },
  jalali_defer: { iso: null, pretty: null },
  jalali_start: { iso: null, pretty: null },
  jalali_end: { iso: null, pretty: null },
  theme: "",
  priority: "",
  okr_status: "",
  urgency: 1,
  importance: 2,
  estimated_minutes: null,
  metric_target: null,
  metric_current: null,
  metric_unit: "",
  metric_current_changed_at: null,
  user_pin_rank: null,
  recurrence: "none",
  recurrence_anchor: null,
  created_at: "2026-09-27T08:00:00Z",
  updated_at: "2026-09-27T08:00:00Z",
  today_kind: "action",
  score: 0,
  children_count: 0,
} as WorkItem;

type CheckIn = (id: string, body: Omit<CreateCheckInPayload, "idempotency_key">) => Promise<ExecutionMutationResponse | { pending: true }>;

type Patch = (id: string, body: Record<string, unknown>) => Promise<unknown>;
type Delete = (id: string, mode: "subtree" | "keep_children") => Promise<void>;

function renderSheet(overrides: Partial<{ item: WorkItem; onCheckIn: CheckIn; onPatch: Patch; onDelete: Delete; parentTitle: string; onHierarchy: () => void }> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const onPatch = overrides.onPatch ?? vi.fn<Patch>(async () => undefined);
  const onDelete = overrides.onDelete ?? vi.fn<Delete>(async () => undefined);
  const onCheckIn = overrides.onCheckIn ?? (vi.fn(async () => ({ pending: true as const })) as CheckIn);
  render(
    <QueryClientProvider client={client}>
      <ItemSheet item={overrides.item ?? task} parentTitle={overrides.parentTitle} onHierarchy={overrides.onHierarchy} todayIso="2026-09-27" offline={false}
        onClose={() => undefined} onPatch={onPatch} onCheckIn={onCheckIn} onMetric={() => undefined} onDelete={onDelete} />
    </QueryClientProvider>,
  );
  return { onPatch, onDelete, onCheckIn };
}

describe("lean ItemSheet", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("shows the daily fields and folds the rest under «بیشتر»", () => {
    renderSheet({ parentTitle: "ابتکار نوشتن" });
    expect(screen.getByDisplayValue(task.title)).toBeInTheDocument();
    expect(screen.getByText("زیرمجموعهٔ «ابتکار نوشتن»")).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "وضعیت" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "مهم" })).toBeInTheDocument();
    const more = screen.getByText("بیشتر").closest("details");
    expect(more).not.toHaveAttribute("open");
    expect(screen.getByLabelText("یادداشت").closest("details")).toBeNull();
    expect(screen.queryByText("گزارش اجرا")).toBeNull();
  });

  it("shows a key result's current reading, target and unit on the compact tree card", () => {
    const { container } = render(<MetricLoud compact onMetric={vi.fn()} item={{
      ...task, okr_level: "key_result", metric_current: 42, metric_target: 300, metric_unit: "نسخه",
    }} />);
    expect(container).toHaveTextContent("۴۲ از ۳۰۰ نسخه");
  });

  it("marks a task done through the check-in so history is kept", async () => {
    const onCheckIn = vi.fn(async () => ({ pending: true as const })) as unknown as CheckIn;
    renderSheet({ onCheckIn });
    fireEvent.click(screen.getByRole("button", { name: "انجام شده" }));
    await waitFor(() => expect(onCheckIn).toHaveBeenCalledWith("task-1", expect.objectContaining({ result: "done" })));
  });

  it("edits the title in place and toggles importance", async () => {
    const { onPatch } = renderSheet();
    const input = screen.getByDisplayValue(task.title);
    fireEvent.change(input, { target: { value: "عنوان تازه" } });
    fireEvent.blur(input);
    await waitFor(() => expect(onPatch).toHaveBeenCalledWith("task-1", { title: "عنوان تازه" }));
    fireEvent.click(screen.getByRole("button", { name: "فوری" }));
    await waitFor(() => expect(onPatch).toHaveBeenCalledWith("task-1", { urgency: 3 }));
  });

  it("offers to attach an orphan to a goal", () => {
    const onHierarchy = vi.fn();
    renderSheet({ item: { ...task, parent_id: null }, onHierarchy });
    fireEvent.click(screen.getByRole("button", { name: "مستقل · اتصال به درخت" }));
    expect(onHierarchy).toHaveBeenCalled();
  });

  it("previews everything under an item before it goes to the trash", async () => {
    vi.spyOn(api, "deletePreview").mockResolvedValue({
      item_id: "init-1", total: 3, children_total: 2, counts: { task: 2 }, truncated: false, keep_days: 30,
      items: [
        { id: "init-1", title: "اسباب‌کشی", okr_level: "initiative", status: "in_progress", depth: 0 },
        { id: "t1", title: "خرید کارتن", okr_level: "task", status: "not_started", depth: 1 },
        { id: "t2", title: "رزرو وانت", okr_level: "task", status: "done", depth: 1 },
      ],
    });
    const initiative = { ...task, id: "init-1", title: "اسباب‌کشی", okr_level: "initiative", children_count: 2 } as WorkItem;
    const { onDelete } = renderSheet({ item: initiative });
    fireEvent.click(screen.getByRole("button", { name: "حذف" }));
    expect(await screen.findByText("خرید کارتن")).toBeInTheDocument();
    expect(screen.getByText("رزرو وانت")).toHaveClass("line-through");
    fireEvent.click(screen.getByRole("button", { name: "حذف ۳ مورد" }));
    await waitFor(() => expect(onDelete).toHaveBeenCalledWith("init-1", "subtree"));
  });

  it("can delete only the item and keep its children", async () => {
    vi.spyOn(api, "deletePreview").mockResolvedValue({
      item_id: "init-1", total: 2, children_total: 1, counts: { task: 1 }, truncated: false, keep_days: 30,
      items: [
        { id: "init-1", title: "پروژه", okr_level: "initiative", status: "in_progress", depth: 0 },
        { id: "t1", title: "قدم اول", okr_level: "task", status: "not_started", depth: 1 },
      ],
    });
    const { onDelete } = renderSheet({ item: { ...task, id: "init-1", okr_level: "initiative", children_count: 1 } as WorkItem });
    fireEvent.click(screen.getByRole("button", { name: "حذف" }));
    fireEvent.click(await screen.findByRole("button", { name: "فقط خودش؛ زیرمجموعه‌ها بمانند" }));
    await waitFor(() => expect(onDelete).toHaveBeenCalledWith("init-1", "keep_children"));
  });

  it("keeps the delete sheet open and shows the error when delete fails", async () => {
    vi.spyOn(api, "deletePreview").mockResolvedValue({ item_id: "task-1", total: 1, children_total: 0, counts: {}, truncated: false, keep_days: 30, items: [{ id: "task-1", title: task.title, okr_level: "task", status: "in_progress", depth: 0 }] });
    const onDelete = vi.fn<Delete>(async () => { throw new Error("اتصال قطع است."); });
    renderSheet({ onDelete });
    fireEvent.click(screen.getByRole("button", { name: "حذف" }));
    await screen.findByRole("alertdialog");
    await waitFor(() => expect(screen.getAllByRole("button", { name: "حذف" }).at(-1)).toBeEnabled());
    fireEvent.click(screen.getAllByRole("button", { name: "حذف" }).at(-1)!);
    expect(await screen.findByText("اتصال قطع است.")).toBeInTheDocument();
  });
});
