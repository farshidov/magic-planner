import { describe, expect, it } from "vitest";
import { morningWindowFor } from "./components/AccountSettings";

describe("settings rules that replaced separate settings", () => {
  it("starts the morning window at the morning summary", () => {
    expect(morningWindowFor("08:00")).toEqual({ start: "08:00", end: "09:30" });
    expect(morningWindowFor("23:00")).toEqual({ start: "23:00", end: "23:59" });
  });
});
