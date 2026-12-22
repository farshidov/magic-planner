import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import { api, type WeeklyReviewSnapshot } from "../api";
import { WeeklyReviewSheet } from "./WeeklyReviewSheet";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it("requests an AI preview explicitly and waits for confirmation", async () => {
  const snapshot = { week_start: "2026-09-19", momentum: { completed: 0, planned: 0, percent: null }, execution: { done: 0, partly: 0, did_not_start: 0, confirmed_minutes: 0 }, key_results_updated: 0, summary: { text: "", source: "computed_facts" }, continuity: { active_weeks: 0, weeks: 4 }, pattern: null, reflection: { useful: false, answer: "", prompt: "" }, execution_outcome_mismatch: { detected: false }, review: { status: "open", updated_at: null }, next_week: { start: "2026-09-26", end: "2026-10-02", days: [{ date: "2026-09-28", commitment: null, eligible_tasks: [{ id: "task", title: "کار" }], suggested_task: null, editable: true }] } } as unknown as WeeklyReviewSnapshot;
  vi.spyOn(api, "weeklyReview").mockResolvedValue(snapshot);
  const proposal = vi.spyOn(api, "proposeWeeklyAdjustment").mockResolvedValue({ draft_id: "draft", kind: "weekly_adjust", proposal: { action: "apply_weekly_adjustments", adjustments: [{ date: "2026-09-28", task_id: "task", expected_commitment_id: null }] }, expires_at: "2026-10-01", needs_confirm: true });
  const apply = vi.spyOn(api, "applyDraft").mockResolvedValue({ ok: true });
  render(<QueryClientProvider client={new QueryClient()}><WeeklyReviewSheet open offline={false} onClose={() => {}} onSaved={() => {}} /></QueryClientProvider>);
  fireEvent.click(await screen.findByRole("button", { name: "پیشنهاد هوشمند هفته" }));
  await waitFor(() => expect(proposal).toHaveBeenCalledOnce());
  expect(await screen.findByText("پیش‌نویس تغییرها")).toBeTruthy();
  expect(apply).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "تأیید تغییرهای باقی‌مانده" }));
  await waitFor(() => expect(apply).toHaveBeenCalledOnce());
  proposal.mockResolvedValueOnce({ draft_id: "blocked", kind: "weekly_adjust", proposal: { action: "apply_weekly_adjustments", adjustments: [] }, expires_at: "2026-10-01", needs_confirm: true, decision: { run_id: "run", attempt_count: 3, mode: "hold", shadow: false, code_blocked: true, options: {}, judgments: {}, blocker: "invalid", clarification_question: "کدام کار را می‌خواهید؟" } });
  fireEvent.click(await screen.findByRole("button", { name: "پیشنهاد هوشمند هفته" }));
  expect(await screen.findByText("کدام کار را می‌خواهید؟")).toBeTruthy();
  expect(screen.getByRole("button", { name: "تأیید تغییرهای باقی‌مانده" })).toHaveProperty("disabled", true);
  expect(apply).toHaveBeenCalledOnce();
});
