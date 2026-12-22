import { describe, expect, it } from "vitest";
import { hasServerDelivery, reminderAttention, shouldNotifyLocally } from "./reminderProjection";
import type { Reminder } from "./types";

const reminder = (status?: NonNullable<Reminder["server_delivery"]>["status"]): Reminder => ({
  kind: "due_today",
  work_item_id: "item-1",
  title: "کار امروز",
  fire_on: "2026-11-13",
  quiet_suppressed: false,
  ...(status ? {
    server_delivery: {
      delivery_id: "delivery-1",
      source_local_date: "2026-11-13",
      event_kind: "due_fallback" as const,
      status,
      planned_for: "2026-11-13T04:30:00Z",
    },
  } : {}),
});

describe("reminder projection", () => {
  it("does not turn an untimed Today row into an immediate notification", () => {
    expect(shouldNotifyLocally(reminder())).toBe(false);
    expect(shouldNotifyLocally(reminder(), { foregroundFallback: true })).toBe(true);
    expect(shouldNotifyLocally({ ...reminder(), remind_time: "18:45", ready: true })).toBe(true);
    expect(shouldNotifyLocally({ ...reminder(), remind_time: "18:45", ready: false })).toBe(false);
    expect(shouldNotifyLocally({ ...reminder(), kind: "overdue" })).toBe(true);
    expect(shouldNotifyLocally({ ...reminder("sent"), remind_time: "18:45" })).toBe(false);
    expect(shouldNotifyLocally({ ...reminder(), remind_time: "18:45", quiet_suppressed: true })).toBe(false);
  });
  it("recognizes every non-terminal server delivery as owned by the device", () => {
    expect(hasServerDelivery(reminder("scheduled"))).toBe(true);
    expect(hasServerDelivery(reminder("sending"))).toBe(true);
    expect(hasServerDelivery(reminder("sent"))).toBe(true);
    expect(hasServerDelivery(reminder("unknown"))).toBe(true);
    expect(hasServerDelivery(reminder())).toBe(false);
    expect(hasServerDelivery({
      ...reminder(),
      server_delivery: {
        delivery_id: "daily-1",
        source_local_date: "2026-11-13",
        event_kind: "morning_digest",
        status: "sent",
        planned_for: "2026-11-13T04:30:00Z",
      },
    })).toBe(true);
  });

  it("still keeps server-owned rows out of duplicate attention cards", () => {
    const rows = reminderAttention([reminder("scheduled")], []);
    expect(rows).toHaveLength(1);
    expect(hasServerDelivery(rows[0])).toBe(true);
  });
});
