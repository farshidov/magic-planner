import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type GoogleCalendarConnectionSnapshot } from "../api";
import { GoogleCalendarSettings } from "./GoogleCalendarSettings";

const connected: GoogleCalendarConnectionSnapshot = {
  enabled: true,
  configured: true,
  mirroring_enabled: true,
  connection: {
    provider: "google",
    status: "connected",
    mirror_scope_granted: true,
    last_successful_sync_at: null,
    last_error_code: "",
    planner_calendar: null,
    calendars: [
      {
        id: "calendar-1",
        summary: "شخصی",
        time_zone: "Asia/Tehran",
        selected: true,
        active: true,
        sync_status: "ready",
        last_successful_sync_at: null,
        last_error_code: "",
      },
      {
        id: "calendar-2",
        summary: "کار",
        time_zone: "Asia/Tehran",
        selected: false,
        active: true,
        sync_status: "queued",
        last_successful_sync_at: null,
        last_error_code: "",
      },
    ],
  },
};

function renderSettings(enabled = true, mirroringEnabled = false) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <GoogleCalendarSettings enabled={enabled} mirroringEnabled={mirroringEnabled} />
    </QueryClientProvider>,
  );
}

describe("GoogleCalendarSettings", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("checks whether a connection exists while the workspace flag is off, then hides an empty integration", async () => {
    const read = vi.spyOn(api, "googleCalendarConnection");
    read.mockResolvedValue({ ...connected, enabled: false, connection: null });
    const { container } = renderSettings(false);
    expect(container.firstChild).toBeNull();
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
    expect(container.firstChild).toBeNull();
  });

  it("keeps the disconnect action available after calendar access is disabled", async () => {
    vi.spyOn(api, "googleCalendarConnection").mockResolvedValue({ ...connected, enabled: false });
    const disconnect = vi.spyOn(api, "disconnectGoogleCalendar").mockResolvedValue({ disconnected: true, message: "اتصال قطع شد" });
    renderSettings(false);
    expect(await screen.findByText(/استفادهٔ Pro از تقویم در این فضا متوقف است/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "قطع اتصال و پاک‌کردن داده‌های تقویم" }));
    fireEvent.click(screen.getByRole("button", { name: "قطع اتصال" }));
    await waitFor(() => expect(disconnect).toHaveBeenCalledTimes(1));
  });

  it("saves an explicit calendar selection and explains privacy boundaries", async () => {
    vi.spyOn(api, "googleCalendarConnection").mockResolvedValue(connected);
    const save = vi.spyOn(api, "selectGoogleCalendars").mockResolvedValue({ selected: 2, message: "انتخاب ذخیره شد" });
    renderSettings();

    expect(await screen.findByText(/عنوان، توضیح و مهمان‌های رویدادها/)).toBeTruthy();
    fireEvent.click(await screen.findByRole("checkbox", { name: /کار/ }));
    fireEvent.click(screen.getByRole("button", { name: "ذخیرهٔ انتخاب‌ها" }));
    await waitFor(() => expect(save).toHaveBeenCalledWith(["calendar-1", "calendar-2"]));
    expect((await screen.findByRole("status")).textContent).toContain("انتخاب ذخیره شد");
  });

  it("requires confirmation before disconnecting and removing cached calendar data", async () => {
    vi.spyOn(api, "googleCalendarConnection").mockResolvedValue(connected);
    const disconnect = vi.spyOn(api, "disconnectGoogleCalendar").mockResolvedValue({ disconnected: true, message: "داده‌های محلی پاک شدند" });
    renderSettings();

    fireEvent.click(await screen.findByRole("button", { name: "قطع اتصال و پاک‌کردن داده‌های تقویم" }));
    expect(screen.getByRole("alertdialog")).toBeTruthy();
    expect(disconnect).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "قطع اتصال" }));
    await waitFor(() => expect(disconnect).toHaveBeenCalledTimes(1));
    expect((await screen.findByRole("status")).textContent).toContain("داده‌های محلی پاک شدند");
  });

  it("requires a separate explicit action before creating the Planner-owned calendar", async () => {
    vi.spyOn(api, "googleCalendarConnection").mockResolvedValue(connected);
    const enable = vi.spyOn(api, "enableGoogleCalendarMirroring").mockResolvedValue({
      status: "creating", message: "تقویم در صف آماده‌سازی است",
    });
    renderSettings(true, true);

    fireEvent.click(await screen.findByRole("button", { name: "ساخت تقویم اختصاصی و روشن‌کردن همگام‌سازی" }));
    await waitFor(() => expect(enable).toHaveBeenCalledTimes(1));
    expect((await screen.findByRole("status")).textContent).toContain("صف آماده‌سازی است");
  });

  it("surfaces an explicit choice for a simultaneous calendar edit", async () => {
    const connection = connected.connection;
    if (!connection) throw new Error("fixture must be connected");
    const withConflict: GoogleCalendarConnectionSnapshot = {
      ...connected,
      connection: {
        ...connection,
        planner_calendar: {
          status: "ready",
          mirror_enabled: true,
          last_error_code: "",
          last_reconciled_at: null,
          open_cases: [{
            id: "case-1",
            kind: "simultaneous_edit",
            focus_block_id: "block-1",
            task_title: "گزارش هفتگی",
            local_start_at: null,
            local_end_at: null,
            external_start_at: null,
            external_end_at: null,
            status: "open",
          }],
        },
      },
    };
    vi.spyOn(api, "googleCalendarConnection").mockResolvedValue(withConflict);
    const resolve = vi.spyOn(api, "resolveGoogleCalendarCase").mockResolvedValue({
      resolved: true, case_id: "case-1", resolution: "keep_local",
    });
    renderSettings(true, true);

    expect(await screen.findByText(/گزارش هفتگی/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "نگه‌داشتن زمان برنامه‌ریز" }));
    await waitFor(() => expect(resolve).toHaveBeenCalledWith("case-1", "keep_local"));
  });
});
