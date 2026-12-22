import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "../api";
import type { Reminder, WorkItem } from "../types";
import { Login } from "./Login";
import { TreeView } from "./TreeView";
import { CalendarView } from "./CalendarView";
import { ReminderAttention } from "./ReminderAttention";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it("shows and conceals the login password without submitting or clearing it", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("{}"));
  const onAuthed = vi.fn();
  render(<Login onAuthed={onAuthed} />);
  const field = await screen.findByLabelText("رمز عبور") as HTMLInputElement;
  fireEvent.change(field, { target: { value: "example" } });
  expect(field.type).toBe("password");
  fireEvent.click(screen.getByRole("button", { name: "نمایش رمز" }));
  expect(field.type).toBe("text");
  fireEvent.click(screen.getByRole("button", { name: "پنهان کردن رمز" }));
  expect(field.type).toBe("password");
  expect(field.value).toBe("example");
  expect(onAuthed).not.toHaveBeenCalled();
  expect(fetch).toHaveBeenCalledTimes(1);
});

const item = { id: "open", title: "کار روزانه", parent_id: "parent", recurrence: "daily",
  okr_level: "task", status: "not_started", due_on: "2026-11-29", remind_time: "09:00",
  snoozed_until: "2026-11-29T08:30:00Z" } as WorkItem;

it("keeps the active child visible under a finished initiative and folds dated history", () => {
  const parent = { ...item, id: "parent", parent_id: null, status: "done", okr_level: "initiative", recurrence: "none", title: "پروژه" } as WorkItem;
  const history = ["26", "27", "28"].map(day => ({ ...item, id: day, status: "done" as const, due_on: "2026-11-" + day }));
  const onOpen = vi.fn();
  render(<TreeView items={[parent, ...history, item]} onOpen={onOpen} onMetric={vi.fn()} onCreate={vi.fn()} onReparent={vi.fn()} onProposeAttach={vi.fn()} />);
  fireEvent.click(screen.getByText(/انجام‌شده و کنارگذاشته/));
  const summary = screen.getByText("سوابق انجام (۳)");
  const details = summary.closest("details")!;
  expect(details.open).toBe(false);
  const active = screen.getByRole("button", { name: /جزئیات وظیفه/ });
  expect(details.contains(active)).toBe(false);
  fireEvent.click(active);
  expect(onOpen).toHaveBeenCalledWith(item);
  fireEvent.click(summary);
  const buttons = within(details).getAllByRole("button");
  expect(buttons).toHaveLength(3);
  fireEvent.click(buttons[0]);
  expect(onOpen).toHaveBeenLastCalledWith(history[2]);
});

it("shows the snoozed hour in both day views and deduplicates visible work", async () => {
  const reminder = { work_item_id: item.id, title: item.title, kind: "due_today", remind_time: "09:00" } as Reminder;
  vi.spyOn(api, "calendar").mockResolvedValue({ year: 1405, month: 9, today: "1405-09-08", cells: [
    { gregorian: "2026-11-29", jalali: "1405-09-08", day: 8, count: 1, open_count: 1, done_count: 0, items: [item] },
  ] });
  const shared = { items: [item], reminders: [reminder], onOpen: vi.fn() };
  const { unmount } = render(<CalendarView {...shared} todayIso="2026-11-29" onSelectDay={vi.fn()} />);
  await screen.findByText("۱۲:۰۰ · تعویق");
  expect(screen.getAllByText(item.title)).toHaveLength(1);
  unmount();
  render(<ReminderAttention {...shared} visibleIds={[]} />);
  expect(screen.getByText("ساعت ۱۲:۰۰ · تعویق")).toBeTruthy();
});

it("folds skipped occurrences with other routine history", () => {
  const parent = { ...item, id: "parent", parent_id: null, okr_level: "initiative", recurrence: "none", title: "پروژه" } as WorkItem;
  const skipped = { ...item, id: "yesterday", status: "dropped" as const };
  render(<TreeView items={[parent, skipped, item]} onOpen={vi.fn()} onMetric={vi.fn()} onCreate={vi.fn()} onReparent={vi.fn()} onProposeAttach={vi.fn()} />);
  expect(screen.getByText("سوابق تکرار (۱)").closest("details")!.open).toBe(false);
  expect(screen.getAllByRole("button", { name: /جزئیات وظیفه/ })).toHaveLength(1);
});

it("completes an eligible calendar task without navigation and keeps its title editable", async () => {
  vi.spyOn(api, "calendar").mockResolvedValue({ year: 1405, month: 9, today: "1405-09-08", cells: [
    { gregorian: "2026-11-29", jalali: "1405-09-08", day: 8, count: 1, open_count: 1, done_count: 0, items: [item] },
  ] });
  const complete = vi.fn(async () => {});
  const open = vi.fn();
  render(<CalendarView onOpen={open} onComplete={complete} onSelectDay={vi.fn()} />);
  fireEvent.click(await screen.findByRole("button", { name: "انجام شد: کار روزانه" }));
  expect(complete).toHaveBeenCalledWith(item);
  expect(open).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText(item.title));
  expect(open).toHaveBeenCalledWith(item);
});
