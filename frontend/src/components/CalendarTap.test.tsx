import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api } from "../api";
import { CalendarView } from "./CalendarView";

const grid = { year: 1405, month: 9, today: "1405-09-08", cells: [
  { gregorian: "2026-11-29", jalali: "1405-09-08", day: 8, count: 0, open_count: 0, done_count: 0, items: [] },
  { gregorian: "2026-11-30", jalali: "1405-09-09", day: 9, count: 0, open_count: 0, done_count: 0, items: [] },
] };

beforeEach(() => { vi.spyOn(api, "calendar").mockResolvedValue(grid as never); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.useRealTimers(); });

async function mount() {
  const onSelectDay = vi.fn();
  const onComposeDay = vi.fn();
  render(<CalendarView todayIso="2026-11-29" items={[]} reminders={[]} onOpen={() => {}} onSelectDay={onSelectDay} onComposeDay={onComposeDay} onGoToday={() => {}} />);
  const day = await screen.findByRole("button", { name: /^۹ / });
  return { day, onSelectDay, onComposeDay };
}

it("selects on one tap without opening the new-task box", async () => {
  const { day, onSelectDay, onComposeDay } = await mount();
  fireEvent.click(day);
  expect(onSelectDay).toHaveBeenLastCalledWith("2026-11-30", expect.any(String));
  expect(onComposeDay).not.toHaveBeenCalled();
});

it("opens the new-task box on a double tap", async () => {
  const { day, onComposeDay } = await mount();
  fireEvent.click(day);
  fireEvent.click(day);
  expect(onComposeDay).toHaveBeenCalledWith("2026-11-30", expect.any(String));
});

it("opens the new-task box on a long press", async () => {
  const { day, onComposeDay } = await mount();
  vi.useFakeTimers();
  fireEvent.pointerDown(day);
  act(() => { vi.advanceTimersByTime(600); });
  fireEvent.pointerUp(day);
  fireEvent.click(day);
  expect(onComposeDay).toHaveBeenCalledTimes(1);
});
