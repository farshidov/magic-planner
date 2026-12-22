import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type PlanningTodaySnapshot } from "../api";
import { TodayPlanning } from "./TodayPlanning";

const snapshot: PlanningTodaySnapshot = {
  date: "2026-09-27",
  policy_version: "must-win-v1",
  primary_focus: null,
  must_win: {
    kind: "recommendation",
    commitment: null,
    task: {
      id: "task-1",
      title: "نوشتن برنامه",
      okr_level: "task",
      status: "not_started",
      due_on: null,
      urgency: 1,
      importance: 3,
      updated_at: "2026-09-27T08:00:00Z",
      user_pin_rank: null,
    },
    reason_codes: ["active_fallback"],
    reasons: ["از میان کارهای راهبردی فعال پیشنهاد شده است"],
  },
  must_do: [],
  must_do_overflow: 0,
  must_do_expanded: false,
  other: [],
};

function renderPlanning(data: PlanningTodaySnapshot, offline = false, onQueueCommitment = () => true) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <TodayPlanning
        data={data}
        loading={false}
        failed={false}
        offline={offline}
        onRetry={() => undefined}
        onOpenTask={() => undefined}
        onDone={() => undefined}
        onDefer={() => undefined}
        onQueueCommitment={onQueueCommitment}
        onMove={() => undefined}
        onGoTree={() => undefined}
      />
    </QueryClientProvider>,
  );
}

describe("Today planning", () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); });

  it("shows the Must Win, Must Do, and Other sections and commits only after Start", async () => {
    const start = vi.spyOn(api, "startCommitment").mockResolvedValue({
      commitment: {
        id: "commit-1",
        date: snapshot.date,
        task: snapshot.must_win.task!,
        primary_focus_assignment_id: null,
        status: "active",
        source: "daily_recommendation",
        rescheduled_from_id: null,
        rescheduled_to_id: null,
        planned_at: "2026-09-27T08:00:00Z",
        completed_at: null,
      },
      started: true,
    });
    renderPlanning(snapshot);

    expect(screen.getByRole("heading", { name: "تعهد اصلی امروز" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "کارهای ضروری" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "سایر کارهای امروز" })).toBeTruthy();
    expect(start).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "شروع" }));
    await waitFor(() => expect(start).toHaveBeenCalledOnce());
    expect(start).toHaveBeenCalledWith(expect.objectContaining({
      task_id: "task-1",
      date: snapshot.date,
      expected_commitment_id: null,
      source: "daily_recommendation",
    }));
    expect(await screen.findByText("شروع ثبت شد.")).toBeTruthy();
  });

  it("offers a hierarchy path when there is no strategic candidate", () => {
    const goTree = vi.fn();
    const empty = {
      ...snapshot,
      must_win: { kind: "empty" as const, commitment: null, task: null, reason_codes: [], reasons: [] },
    };
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <TodayPlanning data={empty} loading={false} failed={false} offline={false} onRetry={() => undefined} onOpenTask={() => undefined} onDone={() => undefined} onDefer={() => undefined} onQueueCommitment={() => true} onMove={() => undefined} onGoTree={goTree} />
      </QueryClientProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: /رفتن به سلسله‌مراتب/ }));
    expect(goTree).toHaveBeenCalledOnce();
  });

  it("queues an offline Must Win start as provisional server-validated intent", () => {
    const queue = vi.fn(() => true);
    renderPlanning(snapshot, true, queue);
    fireEvent.click(screen.getByRole("button", { name: "شروع" }));
    expect(queue).toHaveBeenCalledWith(snapshot.must_win.task, snapshot.date, null);
    expect(screen.getByText("شروع به‌صورت موقت ثبت شد و سرور پس از اتصال آن را بررسی می‌کند.")).toBeTruthy();
  });
});
