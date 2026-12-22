import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ReminderPreview } from "../api";
import { ReminderQuickCard } from "./ReminderQuickCard";

const { api } = vi.hoisted(() => ({ api: { reminderPreview: vi.fn(), reminderAct: vi.fn() } }));
vi.mock("../api", () => ({ api }));

const preview: ReminderPreview = {
  kind: "explicit_time",
  item_id: "item-1",
  title: "زنگ به سارا",
  status: "in_progress",
  okr_level: "task",
  due_on: "2026-12-01",
  jalali_due: "۱۰ آذر",
  late: false,
  remind_time: "14:30",
  parent_title: "پروژهٔ خانه",
  acted_action: null,
  snooze_choices: [
    { minutes: 15, label: "۱۵ دقیقه بعد" },
    { minutes: 30, label: "۳۰ دقیقه بعد" },
    { minutes: 60, label: "۱ ساعت بعد" },
    { minutes: 120, label: "۲ ساعت بعد" },
  ],
  snooze_default: 30,
};

function renderCard(overrides: Partial<Parameters<typeof ReminderQuickCard>[0]> = {}) {
  const props = { token: "tok", onClose: vi.fn(), onOpenItem: vi.fn(), onActed: vi.fn(), ...overrides };
  render(<ReminderQuickCard {...props} />);
  return props;
}

describe("ReminderQuickCard", () => {
  afterEach(cleanup);

  beforeEach(() => {
    vi.clearAllMocks();
    api.reminderPreview.mockResolvedValue(preview);
  });

  it("shows the item and marks it done with the push token", async () => {
    api.reminderAct.mockResolvedValue({ ok: true, action: "done", item_id: "item-1", title: "زنگ به سارا", status: "done" });
    const props = renderCard();
    expect(await screen.findByText("زنگ به سارا")).toBeInTheDocument();
    expect(screen.getByText("یادآوری کار")).toBeInTheDocument();
    expect(screen.getByText("پروژهٔ خانه")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "انجام شد" }));
    await waitFor(() => expect(api.reminderAct).toHaveBeenCalledWith("tok", "done", undefined));
    expect(await screen.findByRole("status")).toHaveTextContent("کار انجام شد.");
    expect(props.onActed).toHaveBeenCalledWith(expect.objectContaining({ item_id: "item-1" }));
  });

  it("snoozes for the chosen length", async () => {
    api.reminderAct.mockResolvedValue({ ok: true, action: "snooze", item_id: "item-1", title: "", status: "in_progress", snoozed_until: "2026-12-01T11:00:00Z" });
    renderCard();
    fireEvent.click(await screen.findByRole("button", { name: "۱ ساعت بعد" }));
    await waitFor(() => expect(api.reminderAct).toHaveBeenCalledWith("tok", "snooze", 60));
    expect(await screen.findByRole("status")).toHaveTextContent("دوباره یادآوری می‌کنم");
  });

  it("suppresses stale actions for a paused routine", async () => {
    api.reminderPreview.mockResolvedValue({ ...preview, routine_state: "paused" });
    renderCard();
    expect(await screen.findByText("تکرار این کار فعلاً متوقف است.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "انجام شد" })).toBeNull();
    expect(screen.queryByRole("group", { name: "یادآوری دوباره" })).toBeNull();
  });

  it("drops the item", async () => {
    api.reminderAct.mockResolvedValue({ ok: true, action: "dropped", item_id: "item-1", title: "", status: "dropped" });
    renderCard();
    fireEvent.click(await screen.findByRole("button", { name: "کنار گذاشتن کار" }));
    await waitFor(() => expect(api.reminderAct).toHaveBeenCalledWith("tok", "dropped", undefined));
  });

  it("hides the buttons once the item is already finished, but can still open it", async () => {
    api.reminderPreview.mockResolvedValue({ ...preview, status: "done" });
    const props = renderCard();
    expect(await screen.findByText("این کار انجام شده است.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "انجام شد" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "باز کردن کار" }));
    expect(props.onOpenItem).toHaveBeenCalledWith("item-1");
  });

  it("shows the server's message for a dead token", async () => {
    api.reminderPreview.mockRejectedValue(new Error("این یادآوری دیگر معتبر نیست."));
    renderCard();
    expect(await screen.findByRole("alert")).toHaveTextContent("این یادآوری دیگر معتبر نیست.");
    expect(screen.queryByRole("button", { name: "باز کردن کار" })).not.toBeInTheDocument();
  });

  it("still opens the item when the token is dead but the tap carried the item", async () => {
    api.reminderPreview.mockRejectedValue(new Error("این یادآوری دیگر معتبر نیست."));
    const props = renderCard({ fallbackItemId: "item-9" });
    await screen.findByRole("alert");
    fireEvent.click(screen.getByRole("button", { name: "باز کردن کار" }));
    expect(props.onOpenItem).toHaveBeenCalledWith("item-9");
  });
});
