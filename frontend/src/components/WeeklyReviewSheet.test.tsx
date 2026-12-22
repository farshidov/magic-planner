import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type WeeklyReviewSnapshot } from "../api";
import { WeeklyReviewSheet } from "./WeeklyReviewSheet";

const snapshot: WeeklyReviewSnapshot = {
  week_start: "2026-09-19",
  week_end: "2026-09-25",
  timezone: "Asia/Tehran",
  momentum: { completed: 1, planned: 2, percent: 50 },
  execution: { done: 3, partly: 1, did_not_start: 0, confirmed_minutes: 90 },
  key_results_updated: 0,
  summary: { text: "یک تعهد انجام شد.", source: "computed_facts" },
  execution_outcome_mismatch: {
    detected: false,
    completed_linked_commitments: 0,
    linked_key_results: 0,
    linked_key_results_updated: 0,
    statement: "",
    possible_explanations: [],
  },
  strategy_experiments_enabled: false,
  continuity: { active_weeks: 2, weeks: 4 },
  pattern: null,
  reflection: {
    useful: true,
    answer: "",
    prompt: "کار راهبردی انجام شد، اما فعلاً عدد نتیجهٔ کلیدی تغییر نکرده.",
  },
  review: { id: null, status: "open", updated_at: null },
  next_week: {
    start: "2026-09-26",
    end: "2026-10-02",
    days: Array.from({ length: 7 }, (_, index) => {
      const date = new Date(Date.UTC(2026, 8, 26 + index)).toISOString().slice(0, 10);
      return {
        date,
        commitment: null,
        eligible_tasks: [
          { id: "task-2", title: "آماده‌سازی مصاحبه", okr_level: "task", status: "not_started", due_on: null, urgency: 1, importance: 2, updated_at: "2026-09-27T08:00:00Z", user_pin_rank: null },
        ],
        suggested_task: index === 2 ? { id: "task-2", title: "آماده‌سازی مصاحبه", okr_level: "task", status: "not_started", due_on: null, urgency: 1, importance: 2, updated_at: "2026-09-27T08:00:00Z", user_pin_rank: null } : null,
        editable: date >= "2026-09-27",
      };
    }),
  },
};

function renderSheet(offline = false) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <WeeklyReviewSheet open offline={offline} onClose={() => undefined} onSaved={() => undefined} />
    </QueryClientProvider>,
  );
}

describe("Weekly review", () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); });

  it("separates task, outcome, and confirmed-time facts and only offers reflection when useful", async () => {
    vi.spyOn(api, "weeklyReview").mockResolvedValue(snapshot);
    renderSheet();

    expect(await screen.findByText("۱ از ۲ تعهد راهبردی انجام شد · ۵۰٪")).toBeTruthy();
    expect(screen.getByText("نتیجه‌های کلیدی به‌روز")).toBeTruthy();
    expect(screen.getByText("زمان تأییدشده:")).toBeTruthy();
    expect(screen.getByRole("group", { name: "یک مکث کوتاه، فقط اگر به کارتان می‌آید" })).toBeTruthy();
    expect(screen.queryByText(/پیوسته/)).toBeNull();
  });

  it("saves the review separately from next-week planning and allows explicitly skipping", async () => {
    vi.spyOn(api, "weeklyReview").mockResolvedValue(snapshot);
    const submit = vi.spyOn(api, "submitWeeklyReview").mockResolvedValue({
      ...snapshot,
      review: { id: "review-1", status: "skipped", updated_at: "2026-09-27T10:00:00Z" },
    });
    renderSheet();

    await screen.findByLabelText(/دوشنبه/);
    fireEvent.click(screen.getByRole("button", { name: "این بار رد می‌کنم" }));

    await waitFor(() => expect(submit).toHaveBeenCalledOnce());
    expect(submit).toHaveBeenCalledWith(expect.objectContaining({
      week_start: "2026-09-19",
      status: "skipped",
    }));
    expect(submit.mock.calls[0][0]).not.toHaveProperty("selections");
    expect(await screen.findByText("مرور این هفته رد شد؛ انتخاب‌های برنامه جداگانه باقی می‌مانند.")).toBeTruthy();
  });

  it("shows suggestions without auto-selecting them and applies individually reviewed changes only through Draft", async () => {
    vi.spyOn(api, "weeklyReview").mockResolvedValue(snapshot);
    const receipt = {
      draft_id: "draft-week-1",
      kind: "weekly_adjust",
      proposal: {
        action: "apply_weekly_adjustments",
        week_start: snapshot.week_start,
        adjustments: [
          { date: "2026-09-28", task_id: "task-2", expected_commitment_id: null },
          { date: "2026-09-29", task_id: "task-2", expected_commitment_id: null },
        ],
      },
      expires_at: "2026-09-27T12:00:00Z",
      needs_confirm: true,
    };
    const create = vi.spyOn(api, "createWeeklyAdjustmentDraft").mockResolvedValue(receipt);
    const apply = vi.spyOn(api, "applyDraft").mockResolvedValue({ ok: true });
    renderSheet();

    const suggested = await screen.findByLabelText(/دوشنبه/);
    expect((screen.getByLabelText(/دوشنبه/) as HTMLSelectElement).value).toBe("");
    expect(screen.getByText(/پیشنهاد برنامه‌ریز: آماده‌سازی مصاحبه/)).toBeTruthy();
    expect((screen.getByLabelText(/دوشنبه/) as HTMLSelectElement).options.length).toBeGreaterThan(1);
    fireEvent.change(suggested, { target: { value: "task-2" } });
    fireEvent.change(screen.getByLabelText(/سه‌شنبه/), { target: { value: "task-2" } });
    fireEvent.click(screen.getByRole("button", { name: "بازبینی تغییرهای هفتهٔ بعد" }));

    await waitFor(() => expect(create).toHaveBeenCalledOnce());
    expect(create).toHaveBeenCalledWith(expect.objectContaining({
      week_start: "2026-09-19",
      adjustments: [
        { date: "2026-09-28", task_id: "task-2", expected_commitment_id: null },
        { date: "2026-09-29", task_id: "task-2", expected_commitment_id: null },
      ],
    }));
    const rejectButtons = await screen.findAllByRole("button", { name: /رد تغییر روز/ });
    fireEvent.click(rejectButtons[0]);
    fireEvent.click(screen.getByRole("button", { name: "تأیید تغییرهای باقی‌مانده" }));
    await waitFor(() => expect(apply).toHaveBeenCalledOnce());
    expect(apply.mock.calls[0][0]).toBe("draft-week-1");
    expect(apply.mock.calls[0][1]).toEqual({
      action: "apply_weekly_adjustments",
      adjustments: [{ date: "2026-09-29", task_id: "task-2", expected_commitment_id: null }],
    });
  });

  it("states that an execution/outcome mismatch does not establish causation", async () => {
    vi.spyOn(api, "weeklyReview").mockResolvedValue({
      ...snapshot,
      execution_outcome_mismatch: {
        detected: true,
        completed_linked_commitments: 2,
        linked_key_results: 1,
        linked_key_results_updated: 0,
        statement: "هم‌زمانی اجرای کارها و ثابت‌ماندن عدد نتیجه، علت را مشخص نمی‌کند.",
        possible_explanations: ["outcome_more_time", "actions_not_effective", "external_blocker", "metric_mismatch", "unclear"],
      },
    });
    renderSheet();
    expect(await screen.findByRole("heading", { name: "اجرای کار و نتیجهٔ کلیدی" })).toBeTruthy();
    expect(screen.getByText(/ممکن است نتیجه به زمان بیشتری نیاز داشته باشد/)).toBeTruthy();
    expect(screen.getByText(/علت را مشخص نمی‌کند/)).toBeTruthy();
  });

  it("does not show a zero-denominator percentage or enable writes offline", async () => {
    vi.spyOn(api, "weeklyReview").mockResolvedValue({
      ...snapshot,
      momentum: { completed: 0, planned: 0, percent: null },
      reflection: { useful: false, answer: "", prompt: "" },
    });
    renderSheet(true);
    expect(await screen.findByText("این هفته تعهد راهبردی‌ای برنامه‌ریزی نشده بود.")).toBeTruthy();
    expect(screen.getByText(/برای ذخیرهٔ مرور و برنامهٔ هفتهٔ بعد/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "ذخیرهٔ مرور" })).toHaveProperty("disabled", true);
  });
});
