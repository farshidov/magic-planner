import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api, type AccountDeletionSnapshot } from "../api";
import { AccountLifecycle } from "./AccountLifecycle";

vi.mock("../api", () => ({
  api: {
    accountDeletion: vi.fn(),
    accountExport: vi.fn(),
    requestAccountDeletion: vi.fn(),
    cancelAccountDeletion: vi.fn(),
  },
}));

const idle: AccountDeletionSnapshot = { enabled: false, grace_days: 7, has_password: true, request: null };

describe("AccountLifecycle", () => {
  beforeEach(() => vi.clearAllMocks());

  it("keeps destructive requests hidden while the cleanup executor is disabled", async () => {
    vi.mocked(api.accountDeletion).mockResolvedValue(idle);
    render(<AccountLifecycle />);

    expect(await screen.findByRole("button", { name: "دریافت نسخهٔ داده‌های حساب" })).toBeTruthy();
    expect(screen.queryByText("حذف حساب")).toBeNull();
    expect(screen.queryByRole("button", { name: "ثبت درخواست حذف حساب" })).toBeNull();
    expect(screen.getByRole("button", { name: "دریافت نسخهٔ داده‌های حساب" })).toBeTruthy();
  });

  it("requires the Persian confirmation phrase and submits it with the password", async () => {
    const enabled: AccountDeletionSnapshot = { ...idle, enabled: true };
    const scheduled: AccountDeletionSnapshot = {
      ...enabled,
      request: { id: "delete-1", status: "scheduled", requested_at: "2026-09-27T00:00:00Z", scheduled_for: "2026-10-04T00:00:00Z", blocker_code: "", can_cancel: true },
    };
    vi.mocked(api.accountDeletion).mockResolvedValueOnce(enabled).mockResolvedValueOnce(scheduled);
    vi.mocked(api.requestAccountDeletion).mockResolvedValue({
      request: { id: "delete-2", status: "scheduled", requested_at: "2026-09-27T00:00:00Z", scheduled_for: "2026-10-04T00:00:00Z", blocker_code: "", can_cancel: true },
    });
    render(<AccountLifecycle />);
    await waitFor(() => expect(api.accountDeletion).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByPlaceholderText("رمز فعلی")).toBeTruthy());
    fireEvent.change(screen.getByPlaceholderText("رمز فعلی"), { target: { value: "Strong-Pass-1" } });
    fireEvent.change(screen.getByPlaceholderText("برای تأیید بنویسید: حذف حساب"), { target: { value: "حذف حساب" } });
    fireEvent.click(screen.getByRole("button", { name: "ثبت درخواست حذف حساب" }));

    await waitFor(() => expect(api.requestAccountDeletion).toHaveBeenCalledWith("Strong-Pass-1", "حذف حساب"));
    expect(await screen.findByText(/حذف برای/)).toBeTruthy();
  });

  it("can cancel a waiting request", async () => {
    const snapshot: AccountDeletionSnapshot = {
      enabled: true,
      grace_days: 7,
      has_password: true,
      request: { id: "delete-3", status: "scheduled", requested_at: "2026-09-27T00:00:00Z", scheduled_for: "2026-10-04T00:00:00Z", blocker_code: "", can_cancel: true },
    };
    vi.mocked(api.accountDeletion).mockResolvedValueOnce(snapshot).mockResolvedValueOnce({
      ...snapshot,
      request: { ...snapshot.request!, status: "cancelled", can_cancel: false },
    });
    vi.mocked(api.cancelAccountDeletion).mockResolvedValue({ request: { ...snapshot.request!, status: "cancelled", can_cancel: false } });
    render(<AccountLifecycle />);

    fireEvent.click(await screen.findByRole("button", { name: "لغو درخواست حذف" }));

    await waitFor(() => expect(api.cancelAccountDeletion).toHaveBeenCalledTimes(1));
    expect(await screen.findByText("درخواست حذف لغو شد و داده‌ها باقی می‌مانند.")).toBeTruthy();
  });
});
