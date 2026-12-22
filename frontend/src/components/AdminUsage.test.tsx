import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "../api";
import { AdminUsage } from "./AdminUsage";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });
it("distinguishes partial totals from zero and unknown", async () => {
  vi.spyOn(api, "adminUsage").mockResolvedValue({ month_start: "2026-11-01", plans: [], users: [{ id: 1, email: "user@example.com", is_staff: false, is_active: true, email_verified: true, date_joined: "", last_login: null, plan: "free", items: 0, requests_month: 0, ai_month: 0, ai_breakdown_month: [{ user_id: 1, provider: "p", service: "s", model: "m", requests: 2, input_tokens: 0, input_tokens_unknown_requests: 1, output_tokens: null, output_tokens_unknown_requests: 2, reasoning_tokens: 0, cached_input_tokens: 0, cache_write_tokens: 0, duration_seconds: null, cost_microusd: 0, cost_microusd_unknown_requests: 1, unpriced_requests: 1, unconfirmed_requests: 1 }] }] });
  render(<AdminUsage onClose={() => {}} />);
  expect(await screen.findByText(/توکن ورودی: ۰ \(جمع موارد مشخص؛ ۱ نامشخص\)/)).toBeTruthy();
  expect(screen.getByText(/خروجی: نامشخص/)).toBeTruthy();
  expect(screen.getByText(/هزینهٔ ثبت‌شده: ۰ \(جمع موارد مشخص؛ ۱ نامشخص\)/)).toBeTruthy();
});

it("warns staff while the OpenAI account is out of credit", async () => {
  vi.spyOn(api, "adminUsage").mockResolvedValue({ month_start: "2026-12-01", plans: [], users: [], ai_quota: { at: "2026-12-01T19:00:00+00:00", source: "realtime" } });
  render(<AdminUsage onClose={() => {}} />);
  expect(await screen.findByText("اعتبار OpenAI تمام شده است")).toBeTruthy();
});

it("shows no outage banner normally", async () => {
  vi.spyOn(api, "adminUsage").mockResolvedValue({ month_start: "2026-12-01", plans: [], users: [], ai_quota: null });
  render(<AdminUsage onClose={() => {}} />);
  await screen.findByText(/از ابتدای ماه/);
  expect(screen.queryByTestId("ai-quota-banner")).toBeNull();
});
