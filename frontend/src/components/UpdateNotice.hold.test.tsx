import "@testing-library/jest-dom/vitest";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { APP_VERSION, SEEN_VERSION_KEY } from "../version";
import { setAttentionHold } from "../attentionHold";
import { UpdateNotice } from "./UpdateNotice";

afterEach(() => {
  cleanup();
  setAttentionHold("push-card", false);
  localStorage.clear();
  vi.unstubAllGlobals();
});

describe("UpdateNotice while a reminder card is open", () => {
  it("keeps the what's-new dialog off the card and shows it once the card closes", async () => {
    localStorage.setItem(SEEN_VERSION_KEY, "0.0.1");
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ version: APP_VERSION }))));
    setAttentionHold("push-card", true);
    render(<UpdateNotice />);
    await act(async () => { await Promise.resolve(); });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    act(() => setAttentionHold("push-card", false));
    await waitFor(() => expect(screen.getByRole("dialog")).toBeInTheDocument());
  });
});
