import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AutomationInbox } from "./AutomationInbox";

const { personalApi } = vi.hoisted(() => ({ personalApi: {
  questions: vi.fn(),
  answerAutomation: vi.fn(),
  rejectAutomation: vi.fn(),
  batches: vi.fn(),
  batch: vi.fn(),
  undoBatch: vi.fn(),
} }));

vi.mock("../personal", () => ({ personalApi }));

function renderInbox() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}><AutomationInbox /></QueryClientProvider>);
}

describe("AutomationInbox", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    personalApi.questions.mockResolvedValue({ results: [{ id: "question-1", work_item_id: "item-1", text: "این کار بیشتر به کدام زمینه مربوط است؟", options: [{ key: "study", label: "دانشگاه" }, { key: "none", label: "فعلاً مشخص نکن" }], reason: "دو زمینه نزدیک بودند.", revision: 3, created_at: "2026-11-17T08:00:00Z" }] });
    personalApi.batches.mockResolvedValue({ results: [{ id: "batch-1", status: "applied", summary: "روز انجام تنظیم شد", created_at: "2026-11-17T08:00:00Z", applied_at: "2026-11-17T08:00:00Z", can_undo: true, revision: 7 }] });
    personalApi.answerAutomation.mockResolvedValue({ ok: true });
    personalApi.batch.mockResolvedValue({ id: "batch-1", status: "applied", summary: "روز انجام تنظیم شد", created_at: "2026-11-17T08:00:00Z", applied_at: "2026-11-17T08:00:00Z", can_undo: true, revision: 7, operations: [{ label: "روز انجام", before: null, after: "سه‌شنبه", reason: "از گفتهٔ صریح کاربر" }] });
    personalApi.undoBatch.mockResolvedValue({ id: "batch-1", status: "undone" });
  });

  it("answers an ambiguity and undoes an audited change using its revision", async () => {
    renderInbox();
    fireEvent.click(screen.getByRole("button", { name: "نمایش تغییرهای هوشمند" }));
    expect(await screen.findByText("این کار بیشتر به کدام زمینه مربوط است؟")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "دانشگاه" }));
    await waitFor(() => expect(personalApi.answerAutomation).toHaveBeenCalledWith("question-1", "study", 3));

    fireEvent.click(screen.getByRole("button", { name: "جزئیات" }));
    expect(await screen.findByText("قبل و بعد")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "بازگرداندن این تغییرها" }));
    await waitFor(() => expect(personalApi.undoBatch).toHaveBeenCalledWith("batch-1", 7));
  });
});
