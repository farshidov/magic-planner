import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { api } from "./api";
import type { WorkItem } from "./types";
import { queueOfflineOperation, saveOfflineIdentity, readOfflineOperations } from "./offlineQueue";
import { initializeTheme } from "./theme";
import { faDigits } from "./jalali";

/** The Calendar's reminder hour for a new task: open the time sheet, pick hour and minute, confirm. */
function pickCalendarTime(hhmm: string, openSheet = true) {
  const [hour, minute] = hhmm.split(":");
  if (openSheet) fireEvent.click(screen.getByRole("button", { name: "ساعت یادآوری کار تازه" }));
  fireEvent.change(screen.getByRole("combobox", { name: "ساعت" }), { target: { value: hour } });
  fireEvent.change(screen.getByRole("combobox", { name: "دقیقه" }), { target: { value: minute } });
  fireEvent.click(screen.getByRole("button", { name: /^تنظیم ساعت/ }));
}
const calendarTime = () => screen.getByRole("button", { name: "ساعت یادآوری کار تازه" }).textContent || "";


vi.mock("./api", async (original) => {
  const actual = await original<typeof import("./api")>();
  return { ...actual, restoreSession: vi.fn().mockResolvedValue(true), getToken: () => `x.${btoa(JSON.stringify({ user_id: 12 }))}.x`,
    api: Object.fromEntries(Object.keys(actual.api).map((key) => [key, vi.fn().mockResolvedValue({})])) };
});
vi.mock("./components/UpdateNotice", () => ({ UpdateNotice: () => null }));
vi.mock("./components/InstallBanner", () => ({ InstallBanner: () => null }));
vi.mock("./components/PrimaryFocusControl", () => ({ PrimaryFocusControl: () => <p>advanced focus mounted</p> }));
vi.mock("./components/TodayPlanning", () => ({ TodayPlanning: () => <p>advanced planning mounted</p> }));
vi.mock("./components/WeeklyReviewSheet", () => ({ WeeklyReviewSheet: () => <p>advanced review mounted</p> }));
const blankDate = { iso: null, pretty: null };
const makeItem = (id: string, level: WorkItem["okr_level"], parent: string | null = null): WorkItem => ({
  id: id.replaceAll(" ", "-"), title: id, body: "", parent_id: parent, okr_level: level, is_project: false, status: "not_started", due_on: "2026-11-13", defer_on: null,
  start_on: null, end_on: null, remind_time: null, jalali_due: blankDate, jalali_defer: blankDate, jalali_start: blankDate, jalali_end: blankDate,
  theme: "", priority: "low", okr_status: "active", urgency: 1, importance: 1, estimated_minutes: null, metric_target: null, metric_current: null,
  metric_unit: "", metric_current_changed_at: null, user_pin_rank: null, recurrence: "none", recurrence_anchor: null,
  created_at: "2026-11-13T08:00:00Z", updated_at: "2026-11-13T08:00:00Z", today_kind: "action", score: 1, children_count: 0,
});
const task = makeItem("کار مستقل", "task");
const objective = makeItem("هدف فروش", "objective");
const kr = makeItem("نتیجه فروش", "key_result", objective.id);
const initiative = makeItem("ابتکار فروش", "initiative", kr.id);
const all = [task, objective, kr, initiative];
const grid = (year = 1405, month = 8) => ({ year, month, today: "1405-08-22", cells: [
  { gregorian: "2026-11-13", jalali: "1405-08-22", day: 22, count: 1, open_count: 1, done_count: 0, items: [task] },
  { gregorian: "2026-11-14", jalali: "1405-08-23", day: 23, count: 0, open_count: 0, done_count: 0, items: [] },
] });
function mount() {
  vi.mocked(api.features).mockResolvedValue({ features: { weekly_planning: false, calendar_sync: true, calendar_mirroring: true } } as never);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const view = render(<QueryClientProvider client={client}><App /></QueryClientProvider>);
  return { ...view, client };
}
beforeEach(() => {
  // clearAllMocks keeps queued Once values and persistent overrides; start every test from the default stub.
  for (const fn of Object.values(api)) (fn as ReturnType<typeof vi.fn>).mockReset().mockResolvedValue({});
  localStorage.clear();
  window.history.replaceState({}, "", "/");
  vi.mocked(api.me).mockResolvedValue({ id: 12, email: "test@example.com", workspace_id: "ws", timezone: "Asia/Tehran", quiet_start: "22:00", quiet_end: "08:00" } as never);
  vi.mocked(api.workspace).mockResolvedValue({} as never);
  vi.mocked(api.billingOverview).mockRejectedValue(new Error("not needed"));
  vi.mocked(api.planningToday).mockResolvedValue({ must_win: { task: null }, must_do: [], other: [] } as never);
  vi.mocked(api.items).mockResolvedValue(all);
  vi.mocked(api.today).mockResolvedValue({ items: [task], today: "2026-11-13", jalali_today: "۲۲ آبان", empty_copy: "", cta_tree: "", cta_inbox: "" });
  vi.mocked(api.reminders).mockResolvedValue({ reminders: [{ kind: "overdue", title: task.title, work_item_id: task.id, fire_on: "2026-11-13", quiet_suppressed: false }], jalali_today: "۲۲ آبان" });
  vi.mocked(api.calendar).mockImplementation(async (year, month) => grid(year, month) as never);
  vi.mocked(api.executionHistory).mockResolvedValue({ records: [], offset: 0, limit: 20, total: 0, more: false, latest_checkin: null, commitment_options: [] });
});
afterEach(() => { cleanup(); vi.clearAllMocks(); vi.unstubAllGlobals(); });

describe("app shell", () => {
  it("offers a retry instead of claiming an interrupted Today list is empty", async () => {
    vi.mocked(api.today).mockRejectedValueOnce(new Error("network"));
    mount();
    await screen.findByText("کارهای امروز دریافت نشد.");
    expect(screen.queryByText("هنوز کاری برای امروز نیست.")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "تلاش دوباره" }));
    expect(await screen.findByText(task.title)).toBeInTheDocument();
    expect(api.today).toHaveBeenCalledTimes(2);
  });
  it("shows Today before the full item list has loaded", async () => {
    let releaseItems: (rows: WorkItem[]) => void = () => undefined;
    vi.mocked(api.items).mockImplementation(() => new Promise<WorkItem[]>((resolve) => { releaseItems = resolve; }));
    mount();
    expect(await screen.findByText(task.title)).toBeInTheDocument();
    releaseItems(all);
  });
  it("updates an edited item in place without reloading the item list", async () => {
    mount();
    await screen.findByText(task.title);
    await waitFor(() => expect(api.items).toHaveBeenCalledTimes(1));
    vi.mocked(api.patchItem).mockResolvedValue({ ...task, title: "عنوان تازه", updated_at: "2026-11-13T09:00:00Z" });
    vi.mocked(api.today).mockResolvedValue({ items: [{ ...task, title: "عنوان تازه" }], today: "2026-11-13", jalali_today: "۲۲ آبان", empty_copy: "", cta_tree: "", cta_inbox: "" });
    fireEvent.click(screen.getByText(task.title));
    const title = await screen.findByDisplayValue(task.title);
    fireEvent.change(title, { target: { value: "عنوان تازه" } });
    fireEvent.blur(title);
    await waitFor(() => expect(api.patchItem).toHaveBeenCalled());
    await waitFor(() => expect(api.today).toHaveBeenCalledTimes(2));
    expect(api.items).toHaveBeenCalledTimes(1);
    expect(api.me).toHaveBeenCalledTimes(1);
  });
  it("reports a permission decision from the reminder gesture", async () => {
    vi.stubGlobal("Notification", { permission: "default", requestPermission: vi.fn().mockResolvedValue("denied") });
    mount();
    fireEvent.click(await screen.findByRole("button", { name: "فعال کردن یادآوری روی گوشی" }));
    await waitFor(() => expect(api.reportNotification).toHaveBeenCalledWith({ kind: "permission", result: "denied" }));
    expect(api.reportNotification).not.toHaveBeenCalledWith(expect.objectContaining({ kind: "test" }));
  });
  it("reports a test as requested only after the explicit reminder gesture", async () => {
    let status = "default";
    class FakeNotification {
      static get permission() { return status; }
      static async requestPermission() { status = "granted"; return "granted"; }
      onclick: (() => void) | null = null;
      close() {}
    }
    vi.stubGlobal("Notification", FakeNotification);
    mount();
    fireEvent.click(await screen.findByRole("button", { name: "فعال کردن یادآوری روی گوشی" }));
    await waitFor(() => expect(api.reportNotification).toHaveBeenCalledWith({ kind: "test", result: "requested" }));
    expect(api.reportNotification).toHaveBeenCalledWith({ kind: "permission", result: "granted" });
    expect(vi.mocked(api.reportNotification).mock.calls.filter(([value]) => value.kind === "test")).toHaveLength(1);
  });
  it("exposes the theme switch in the header and keeps the selection while changing tabs", async () => {
    initializeTheme();
    mount();
    fireEvent.click(await screen.findByRole("button", { name: "تغییر به حالت تیره" }));
    expect(document.documentElement.dataset.theme).toBe("dark");
    fireEvent.click(within(screen.getByRole("navigation", { name: "بخش‌های اصلی" })).getByRole("button", { name: "تقویم" }));
    expect(await screen.findByRole("button", { name: "تغییر به حالت روشن" })).toBeTruthy();
    expect(document.documentElement.dataset.theme).toBe("dark");
    fireEvent.click(screen.getByRole("button", { name: "تغییر به حالت روشن" }));
  });

  it("opens an authenticated item deep link after the item catalog loads", async () => {
    window.history.replaceState({}, "", `/?item=${encodeURIComponent(initiative.id)}`);
    mount();
    expect(await screen.findByRole("dialog", { name: initiative.title })).toBeTruthy();
    expect(window.location.search).toBe("");
  });

  it("has one shell: three tabs, the assistant in the header, and a lean item sheet", async () => {
    mount();
    const nav = await screen.findByRole("navigation", { name: "بخش‌های اصلی" });
    expect(within(nav).getAllByRole("button").map((x) => x.textContent)).toEqual(["امروز", "سلسله مراتب", "تقویم"]);
    expect(screen.getByRole("button", { name: "دستیار" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "گفتگوی زنده" })).toBeNull();
    expect(api.onboarding).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole("button", { name: /وظیفه.*کار مستقل/ }));
    expect(screen.queryByText("گزارش اجرا")).toBeNull();
    expect(api.executionHistory).not.toHaveBeenCalled();
  });
  it("moves a deleted item to the trash and restores it from the toast", async () => {
    vi.mocked(api.deletePreview).mockResolvedValue({ item_id: task.id, total: 1, children_total: 0, counts: {}, truncated: false, keep_days: 30, items: [{ id: task.id, title: task.title, okr_level: "task", status: "not_started", depth: 0 }] });
    vi.mocked(api.deleteItem).mockResolvedValue({ batch_id: "batch-1", deleted: 1, kept_children: 0 });
    vi.mocked(api.restoreTrash).mockResolvedValue({ restored: 1, detached: 0 });
    mount();
    fireEvent.click(await screen.findByRole("button", { name: /وظیفه.*کار مستقل/ }));
    fireEvent.click(screen.getByRole("button", { name: "حذف" }));
    await screen.findByRole("alertdialog");
    await waitFor(() => expect(screen.getAllByRole("button", { name: "حذف" }).at(-1)).toBeEnabled());
    fireEvent.click(screen.getAllByRole("button", { name: "حذف" }).at(-1)!);
    await waitFor(() => expect(api.deleteItem).toHaveBeenCalledWith(task.id, "subtree"));
    fireEvent.click(await screen.findByRole("button", { name: "بازگردانی" }));
    await waitFor(() => expect(api.restoreTrash).toHaveBeenCalledWith("batch-1"));
  });
  it("returns from hierarchy to its originating item, keeps child context, and confirms only legal attachment", async () => {
    mount();
    fireEvent.click(await screen.findByRole("button", { name: /وظیفه.*کار مستقل/ }));
    fireEvent.click(screen.getByRole("button", { name: "مستقل · اتصال به درخت" }));
    expect(await screen.findByText(/وصل کردن «کار مستقل»/)).toBeTruthy();
    fireEvent.click(await screen.findByRole("button", { name: /جزئیات هدف: هدف فروش/ }));
    expect(screen.queryByRole("button", { name: "انتخاب به‌عنوان والد" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "بازگشت" }));
    fireEvent.click(screen.getByRole("button", { name: /جزئیات ابتکار عمل: ابتکار فروش/ }));
    fireEvent.click(screen.getByRole("button", { name: "انتخاب به‌عنوان والد" }));
    expect(api.patchItem).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "تأیید" }));
    await waitFor(() => expect(api.patchItem).toHaveBeenCalledWith(task.id, expect.objectContaining({ parent_id: initiative.id })));
    expect(await screen.findByRole("dialog", { name: task.title })).toBeTruthy();
    expect(screen.getByText("زیرمجموعهٔ «ابتکار فروش»")).toBeTruthy();
  });
  it("keeps calendar selection, capture draft and reminder time through contextual navigation and refetch; NLP beats pin", async () => {
    const { client } = mount();
    fireEvent.click(await screen.findByRole("button", { name: "تقویم" }));
    fireEvent.click(await screen.findByRole("button", { name: /^۲۳ / }));
    const input = screen.getByRole("textbox", { name: "تعریف کار" });
    fireEvent.change(input, { target: { value: "فردا تماس بگیر" } });
    pickCalendarTime("15:00");
    fireEvent.click(screen.getByText(task.title));
    fireEvent.click(screen.getByRole("button", { name: "مستقل · اتصال به درخت" }));
    fireEvent.click(screen.getByRole("button", { name: "بازگشت" }));
    fireEvent.click(screen.getByRole("button", { name: "بستن" }));
    await client.invalidateQueries({ queryKey: ["items"] });
    expect((input as HTMLInputElement).value).toBe("فردا تماس بگیر");
    expect(calendarTime()).toContain(faDigits("15:00"));
    vi.mocked(api.capture).mockResolvedValue({ draft_id: "draft", proposal: { title: "تماس بگیر", due_on: "2026-11-15", okr_level: "task", urgency: 1, importance: 1 } });
    vi.mocked(api.applyDraft).mockResolvedValue(task as never);
    fireEvent.click(screen.getByRole("button", { name: "افزودن" }));
    await waitFor(() => expect(api.applyDraft).toHaveBeenCalledWith("draft", expect.objectContaining({ due_on: "2026-11-15", remind_time: "15:00" }), expect.any(String)));
    expect(api.capture).toHaveBeenCalledWith(expect.objectContaining({ due_on: "2026-11-14" }));
    expect(screen.getByRole("button", { name: /^۲۳ / }).getAttribute("aria-pressed")).toBe("true");
  });

  it("does not carry a Calendar reminder hour into a later Today capture", async () => {
    mount();
    fireEvent.click(await screen.findByRole("button", { name: "تقویم" }));
    fireEvent.click(await screen.findByRole("button", { name: /^۲۳ / }));
    pickCalendarTime("15:00");
    fireEvent.click(within(screen.getByRole("navigation", { name: "بخش‌های اصلی" })).getByRole("button", { name: "امروز" }));
    vi.mocked(api.capture).mockResolvedValue({ draft_id: "today-capture", proposal: { title: "کار امروز", due_on: "2026-11-13", okr_level: "task", importance: 3, urgency: 1 } });
    vi.mocked(api.applyDraft).mockResolvedValue(task as never);
    fireEvent.change(screen.getByRole("textbox", { name: "تعریف کار" }), { target: { value: "کار امروز" } });
    fireEvent.click(screen.getByRole("button", { name: "افزودن" }));
    await screen.findByText("تأیید کارت");
    fireEvent.click(screen.getByRole("button", { name: "ثبت" }));
    await waitFor(() => expect(api.applyDraft).toHaveBeenCalledWith("today-capture", expect.not.objectContaining({ remind_time: expect.anything() }), expect.any(String)));
  });

  it("uses the accepted NLP date when closing a semantic Calendar draft", async () => {
    mount();
    fireEvent.click(await screen.findByRole("button", { name: "تقویم" }));
    fireEvent.click(await screen.findByRole("button", { name: /^۲۳ / }));
    vi.mocked(api.capture).mockResolvedValue({ draft_id: "semantic-calendar", proposal: { title: "امروز مهم", due_on: "2026-11-13", okr_level: "task", importance: 3, urgency: 1 } });
    fireEvent.change(screen.getByRole("textbox", { name: "تعریف کار" }), { target: { value: "امروز مهم" } });
    fireEvent.click(screen.getByRole("button", { name: "افزودن" }));
    await screen.findByText("تأیید کارت");
    fireEvent.click(screen.getByRole("button", { name: "ثبت" }));
    await waitFor(() => expect(within(screen.getByRole("navigation", { name: "بخش‌های اصلی" })).getByRole("button", { name: "امروز" }).getAttribute("aria-current")).toBe("page"));
  });
  it("queries reminders once and avoids repeating task rows in Today and Calendar", async () => {
    mount();
    await screen.findByRole("button", { name: "سلسله مراتب" });
    await waitFor(() => expect(api.reminders).toHaveBeenCalledTimes(1));
    expect(screen.getAllByText(task.title)).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "تقویم" }));
    await screen.findByRole("button", { name: /^۲۳ / });
    expect(api.reminders).toHaveBeenCalledTimes(1);
    expect(screen.getAllByText(task.title)).toHaveLength(1);
  });
  it("opens details for all levels and returns keyboard focus to the originating row", async () => {
    mount();
    const source = await screen.findByRole("button", { name: /وظیفه.*کار مستقل/ });
    source.focus();
    fireEvent.click(source);
    fireEvent.click(screen.getByRole("button", { name: "مستقل · اتصال به درخت" }));
    for (const [level, title] of [["هدف", objective.title], ["نتیجه کلیدی", kr.title], ["ابتکار عمل", initiative.title]] as const) {
      // The ancestor chain comes from the full items list, which loads after Today settles.
      fireEvent.click(await screen.findByRole("button", { name: `جزئیات ${level}: ${title}` }));
      expect(screen.getByRole("dialog", { name: title })).toBeTruthy();
      expect(screen.getAllByRole("button", { name: "بازگشت" })).toHaveLength(1);
      fireEvent.click(screen.getByRole("button", { name: "بازگشت" }));
    }
    fireEvent.click(screen.getByRole("button", { name: "بازگشت" }));
    expect(screen.getByRole("dialog", { name: task.title })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "بستن" }));
    await waitFor(() => expect(document.activeElement).toBe(source));
  });
  it("retains month and selected day after a changed reload key", async () => {
    const { client } = mount();
    fireEvent.click(await screen.findByRole("button", { name: "تقویم" }));
    fireEvent.click(await screen.findByRole("button", { name: "بعدی" }));
    await waitFor(() => expect(api.calendar).toHaveBeenLastCalledWith(1405, 9));
    fireEvent.click(screen.getByRole("button", { name: /^۲۳ / }));
    vi.mocked(api.items).mockResolvedValue(all.map((item) => ({ ...item, remind_time: "10:00" })));
    await client.invalidateQueries({ queryKey: ["items"] });
    await waitFor(() => expect(api.calendar).toHaveBeenLastCalledWith(1405, 9));
    expect(screen.getByRole("button", { name: /^۲۳ / }).getAttribute("aria-pressed")).toBe("true");
  });
  it("shows a retry after the first calendar request fails", async () => {
    vi.mocked(api.calendar).mockRejectedValue(new Error("network"));
    mount();
    fireEvent.click(await screen.findByRole("button", { name: "تقویم" }));
    expect(await screen.findByText("تقویم باز نشد.")).toBeTruthy();
    vi.mocked(api.calendar).mockImplementation(async (year, month) => grid(year, month) as never);
    fireEvent.click(await screen.findByRole("button", { name: "تلاش دوباره" }));
    expect(await screen.findByRole("button", { name: /^۲۳ / })).toBeTruthy();
  });

  it("restores the Today row after completion fails", async () => {
    vi.mocked(api.createCheckIn).mockRejectedValueOnce(new Error("ثبت انجام نشد."));
    mount();
    const complete = await screen.findByRole("button", { name: `انجام شد: ${task.title}` });
    fireEvent.click(complete);
    expect(await screen.findByText("ثبت انجام نشد.")).toBeTruthy();
    expect(complete.closest(".wg-row-in")?.className).not.toContain("opacity-0");
    expect(complete).toBeEnabled();
  });

  it("replays only this account's queued capture and preserves server date precedence", async () => {
    saveOfflineIdentity("12", "ws");
    queueOfflineOperation("12", "ws", { kind: "capture", target_id: null, local_ref: null, payload: { title: "فردا تماس", due_on: "2026-11-14" }, expected_revision: null });
    queueOfflineOperation("99", "other", { kind: "capture", target_id: null, local_ref: null, payload: { title: "حساب دیگر" }, expected_revision: null });
    vi.mocked(api.capture).mockResolvedValue({ draft_id: "offline-draft", proposal: { title: "تماس", okr_level: "task", due_on: "2026-11-15", importance: 1, urgency: 1 } });
    vi.mocked(api.applyDraft).mockResolvedValue(task as never);
    mount();
    await waitFor(() => expect(api.applyDraft).toHaveBeenCalledWith("offline-draft", expect.objectContaining({ due_on: "2026-11-15" }), expect.any(String)));
    expect(api.capture).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(readOfflineOperations("12")[0].status).toBe("synced"));
    expect(readOfflineOperations("99")[0].status).toBe("pending");
  });

  it("retries a lost capture apply with the same accepted payload and key", async () => {
    const row = queueOfflineOperation("12", "ws", {
      kind: "capture", target_id: null, local_ref: null, payload: { title: "تماس" }, expected_revision: null,
    });
    saveOfflineIdentity("12", "ws");
    vi.mocked(api.capture).mockResolvedValue({ draft_id: "offline-draft", proposal: { title: "تماس", okr_level: "task", due_on: "2026-11-15", importance: 1, urgency: 1 } });
    vi.mocked(api.applyDraft).mockRejectedValueOnce(new TypeError("lost reply")).mockResolvedValueOnce(task as never);
    mount();

    await waitFor(() => expect(api.applyDraft).toHaveBeenCalledTimes(1));
    expect(api.capture).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ due_on: undefined }));
    expect(readOfflineOperations("12")[0].payload).toMatchObject({ draft_id: "offline-draft", accepted: { due_on: "2026-11-15" } });
    fireEvent.click(await screen.findByRole("button", { name: "تلاش دوباره" }));
    await waitFor(() => expect(readOfflineOperations("12")[0].status).toBe("synced"));
    expect(api.capture).toHaveBeenCalledTimes(1);
    expect(vi.mocked(api.applyDraft).mock.calls).toEqual([
      ["offline-draft", expect.objectContaining({ due_on: "2026-11-15" }), row.operation_id],
      ["offline-draft", expect.objectContaining({ due_on: "2026-11-15" }), row.operation_id],
    ]);
  });

  it("keeps the capture text if neither the server nor local storage accepts it", async () => {
    vi.mocked(api.capture).mockRejectedValue(new TypeError("offline"));
    const setItem = Storage.prototype.setItem;
    const storage = vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, key, value) {
      if (key.startsWith("wg_offline_ops_v2:")) throw new DOMException("full", "QuotaExceededError");
      return setItem.call(this, key, value);
    });
    try {
      mount();
      const input = await screen.findByRole("textbox", { name: "تعریف کار" });
      fireEvent.change(input, { target: { value: "پیگیری تماس" } });
      fireEvent.click(screen.getByRole("button", { name: "افزودن" }));
      await screen.findByText("ذخیرهٔ محلی ممکن نشد؛ فضای دستگاه را بررسی کنید.");
      expect(input).toHaveValue("پیگیری تماس");
      expect(readOfflineOperations("12")).toEqual([]);
    } finally { storage.mockRestore(); }
  });

  it("keeps an offline semantic capture reminder through tab changes before confirmation", async () => {
    saveOfflineIdentity("12", "ws");
    queueOfflineOperation("12", "ws", {
      kind: "capture",
      target_id: null,
      local_ref: null,
      payload: { title: "تماس مهم", due_on: "2026-11-14", remind_time: "15:00" },
      expected_revision: null,
    });
    vi.mocked(api.capture).mockResolvedValue({
      draft_id: "offline-semantic",
      proposal: { title: "تماس مهم", okr_level: "task", due_on: "2026-11-14", importance: 3, urgency: 1 },
    });
    vi.mocked(api.applyDraft).mockResolvedValue(task as never);
    mount();
    await screen.findByText("تأیید کارت");
    fireEvent.click(screen.getByRole("button", { name: "تقویم" }));
    fireEvent.click(await screen.findByRole("button", { name: /^۲۳ / }));
    pickCalendarTime("16:00");
    fireEvent.click(screen.getByRole("button", { name: "ثبت" }));
    await waitFor(() => expect(api.applyDraft).toHaveBeenCalledWith(
      "offline-semantic",
      expect.objectContaining({ due_on: "2026-11-14", remind_time: "15:00" }),
      expect.any(String),
    ));
    expect(calendarTime()).toContain(faDigits("16:00"));
  });

  it("shows stale and overdue exceptions once in a compact attention group", async () => {
    const overdue = { ...task, id: "late", title: "کار عقب‌افتاده", due_on: "2026-11-10" };
    const stale = { ...kr, today_kind: "update_current" as const };
    vi.mocked(api.today).mockResolvedValue({ items: [task, overdue, stale], today: "2026-11-13", jalali_today: "۲۲ آبان", empty_copy: "", cta_tree: "", cta_inbox: "" });
    mount();
    // Overdue work gets its own rows (complete / later); KR prompts stay under «نیاز به توجه».
    const late = await screen.findByRole("region", { name: "عقب‌افتاده" });
    expect(within(late).getByText(overdue.title)).toBeTruthy();
    expect(within(late).getByRole("button", { name: `انجام شد: ${overdue.title}` })).toBeTruthy();
    const exceptions = screen.getByRole("region", { name: "نیاز به توجه" });
    expect(within(exceptions).getByText(stale.title)).toBeTruthy();
    expect(screen.getAllByText(overdue.title)).toHaveLength(1);
    expect(screen.getAllByText(stale.title)).toHaveLength(1);
  });

  it("keeps inferred semantic changes on the cream confirmation sheet", async () => {
    vi.mocked(api.capture).mockResolvedValue({ draft_id: "semantic", proposal: { title: "تماس", okr_level: "task", due_on: "2026-11-13", importance: 3, urgency: 1 } });
    mount();
    fireEvent.change(await screen.findByRole("textbox", { name: "تعریف کار" }), { target: { value: "تماس مهم" } });
    fireEvent.click(screen.getByRole("button", { name: "افزودن" }));
    expect(await screen.findByText("تأیید کارت")).toBeTruthy();
    expect(api.applyDraft).not.toHaveBeenCalled();
  });

  it("shows one quiet goal suggestion receipt and confirms or rejects it without duplicating the task", async () => {
    const created = { ...task, id: "created-task", title: "گزارش فروش", parent_id: null };
    const receipt = { status: "ready" as const, draft_id: "goal-draft", child_id: created.id, parent_id: initiative.id, confidence: 0.82, reason: "اشتراک واژه‌های کلیدی", source: "capture", needs_confirm: true };
    vi.mocked(api.capture).mockResolvedValue({ draft_id: "capture-draft", proposal: { title: created.title, okr_level: "task", due_on: "2026-11-13", importance: 1, urgency: 1 } });
    vi.mocked(api.applyDraft).mockImplementation(async (_id, accepted) => {
      if (accepted?.action === "reparent") return { ...created, parent_id: initiative.id } as never;
      return { ...created, goal_suggestion: receipt } as never;
    });
    mount();
    fireEvent.change(await screen.findByRole("textbox", { name: "تعریف کار" }), { target: { value: created.title } });
    fireEvent.click(screen.getByRole("button", { name: "افزودن" }));
    const suggestionToast = await screen.findByRole("status");
    expect(within(suggestionToast).getByText(new RegExp(created.title))).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "بررسی پیشنهاد" }));
    expect(await screen.findByText("پیشنهاد اتصال به هدف")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "وصل شود" }));
    await waitFor(() => expect(api.applyDraft).toHaveBeenCalledWith("goal-draft", expect.objectContaining({ action: "reparent", child_id: created.id, parent_id: initiative.id }), "goal-draft"));
    expect(screen.queryByRole("status")).toBeNull();

    vi.mocked(api.applyDraft).mockResolvedValue({ ...created, goal_suggestion: receipt } as never);
    vi.mocked(api.rejectDraft).mockResolvedValue({ ok: true } as never);
    fireEvent.change(screen.getByRole("textbox", { name: "تعریف کار" }), { target: { value: "گزارش فروش دوباره" } });
    fireEvent.click(screen.getByRole("button", { name: "افزودن" }));
    await screen.findByRole("status");
    fireEvent.click(screen.getByRole("button", { name: "رد" }));
    await waitFor(() => expect(api.rejectDraft).toHaveBeenCalledWith("goal-draft"));
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("keeps capture quiet when the goal suggestion flag produces no receipt", async () => {
    vi.mocked(api.capture).mockResolvedValue({ draft_id: "capture-no-suggestion", proposal: { title: "کار ساده", okr_level: "task", due_on: "2026-11-13", importance: 1, urgency: 1 } });
    vi.mocked(api.applyDraft).mockResolvedValue({ ...task, id: "created-simple" } as never);
    mount();
    fireEvent.change(await screen.findByRole("textbox", { name: "تعریف کار" }), { target: { value: "کار ساده" } });
    fireEvent.click(screen.getByRole("button", { name: "افزودن" }));
    await waitFor(() => expect(api.applyDraft).toHaveBeenCalled());
    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.queryByText("پیشنهاد اتصال به هدف")).toBeNull();
  });

});
