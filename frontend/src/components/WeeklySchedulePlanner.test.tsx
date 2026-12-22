import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, type ScheduleProposalResponse, type SchedulingPreferences } from "../api";
import { WeeklySchedulePlanner } from "./WeeklySchedulePlanner";

vi.mock("../api", () => ({ api: {
  schedulingPreferences: vi.fn(),
  saveSchedulingPreferences: vi.fn(),
  createScheduleProposal: vi.fn(),
  confirmScheduleProposal: vi.fn(),
} }));

const preferences: SchedulingPreferences = {
  working_windows: [{ weekday: 6, start: "09:00", end: "17:00" }],
  protected_windows: [],
  minimum_focus_minutes: 30,
  weekly_focus_days: 1,
};

const proposal: ScheduleProposalResponse = {
  id: "proposal-1",
  status: "pending",
  expires_at: "2026-10-03T07:00:00Z",
  proposal: {
    week_start: "2026-10-03",
    week_end: "2026-10-09",
    timezone: "Asia/Tehran",
    availability: { calendar_count: 1, last_synced_at: "2026-09-27T08:00:00Z" },
    preferences: { minimum_focus_minutes: 30, weekly_focus_days: 1, working_windows: preferences.working_windows },
    items: [{
      task_id: "task-1", date: "2026-10-03", start: "13:00", duration_minutes: 60,
      task_revision: "2026-09-27T08:00:00Z", estimated_minutes: 60,
      commitment_id: null, reason_codes: [],
    }],
    existing_blocks: [],
    candidate_tasks: [{
      id: "task-1", title: "آماده‌کردن پیشنهاد فروش", updated_at: "2026-09-27T08:00:00Z",
      due_on: null, estimated_minutes: 60,
    }],
    no_capacity_days: [],
    status: "ready",
  },
};

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

describe("WeeklySchedulePlanner", () => {
  beforeEach(() => {
    vi.mocked(api.schedulingPreferences).mockResolvedValue({ preferences, timezone: "Asia/Tehran" });
    vi.mocked(api.createScheduleProposal).mockResolvedValue(proposal);
    vi.mocked(api.confirmScheduleProposal).mockResolvedValue({
      proposal_id: "proposal-1",
      created_count: 1,
      items: [{
        commitment_id: "commitment-1", focus_block_id: "block-1", task_id: "task-1",
        date: "2026-10-03", start: "2026-10-03T09:30:00Z", end: "2026-10-03T10:30:00Z",
        calendar_sync: "pending",
      }],
    });
  });

  afterEach(() => { cleanup(); vi.clearAllMocks(); });

  it("lets the user edit a deterministic proposal and confirms before writing", async () => {
    render(<WeeklySchedulePlanner today="2026-09-27" enabled offline={false} />, { wrapper });
    fireEvent.click(screen.getByRole("button", { name: /تنظیم و پیشنهاد/ }));
    await screen.findByRole("heading", { name: "تنظیم ساعت و برنامهٔ هفته" });
    fireEvent.click(screen.getByRole("button", { name: "پیشنهاد برنامه" }));
    await waitFor(() => expect(api.createScheduleProposal).toHaveBeenCalledWith("2026-09-26"));
    expect(await screen.findByText("آماده‌کردن پیشنهاد فروش")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("زمان شروع FocusBlock"), { target: { value: "10:30" } });
    fireEvent.click(screen.getByRole("button", { name: /بازبینی و تأیید/ }));
    expect(await screen.findByRole("heading", { name: "تأیید برنامهٔ هفته" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "ثبت برنامه" }));
    await waitFor(() => expect(api.confirmScheduleProposal).toHaveBeenCalled());
    expect(vi.mocked(api.confirmScheduleProposal).mock.calls[0][1].items[0]).toMatchObject({
      task_id: "task-1", date: "2026-10-03", start: "10:30", duration_minutes: 60,
    });
    expect(await screen.findByText(/همگام‌سازی ۱ بازه با تقویم در صف است/)).toBeTruthy();
  });

  it("reuses the confirmation key after an uncertain response", async () => {
    vi.mocked(api.confirmScheduleProposal)
      .mockRejectedValueOnce(new Error("Network request failed"))
      .mockResolvedValueOnce({
        proposal_id: "proposal-1", created_count: 1,
        items: [{
          commitment_id: "commitment-1", focus_block_id: "block-1", task_id: "task-1",
          date: "2026-10-03", start: "2026-10-03T09:30:00Z", end: "2026-10-03T10:30:00Z",
          calendar_sync: "pending",
        }],
      });
    render(<WeeklySchedulePlanner today="2026-09-27" enabled offline={false} />, { wrapper });
    fireEvent.click(screen.getByRole("button", { name: /تنظیم و پیشنهاد/ }));
    await screen.findByRole("heading", { name: "تنظیم ساعت و برنامهٔ هفته" });
    fireEvent.click(screen.getByRole("button", { name: "پیشنهاد برنامه" }));
    await screen.findByText("آماده‌کردن پیشنهاد فروش");
    fireEvent.click(screen.getByRole("button", { name: /بازبینی و تأیید/ }));
    fireEvent.click(screen.getByRole("button", { name: "ثبت برنامه" }));
    await screen.findAllByRole("alert");
    const firstKey = vi.mocked(api.confirmScheduleProposal).mock.calls[0][1].idempotency_key;
    fireEvent.click(screen.getByRole("button", { name: "ثبت برنامه" }));
    await waitFor(() => expect(api.confirmScheduleProposal).toHaveBeenCalledTimes(2));
    expect(vi.mocked(api.confirmScheduleProposal).mock.calls[1][1].idempotency_key).toBe(firstKey);
  });

  it("keeps schedule proposals unavailable while the user is offline", () => {
    render(<WeeklySchedulePlanner today="2026-09-27" enabled offline />, { wrapper });
    expect((screen.getByRole("button", { name: /تنظیم و پیشنهاد/ }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/اتصال اینترنت لازم است/)).toBeTruthy();
  });
});
