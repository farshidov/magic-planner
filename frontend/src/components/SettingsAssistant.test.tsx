import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api } from "../api";
import { AssistantSettings, VoicePicker } from "./SettingsAssistant";

const prefs = {
  realtime_voice: "marin", realtime_thinking: "low", assistant_model: "gpt-6-luna",
  voices: ["marin", "cedar"], thinking_levels: ["low", "medium", "high", "xhigh"],
  models: [
    { tier: "easy" as const, model: "gpt-6-luna", label: "سریع و ارزان", enabled: true, input_per_1m: "0.10", output_per_1m: "0.50" },
    { tier: "hard" as const, model: "gpt-6.1-sol", label: "دقیق‌تر", enabled: false, input_per_1m: "2.00", output_per_1m: "10.00" },
  ],
};

let played: string[];
beforeEach(() => {
  played = [];
  vi.stubGlobal("Audio", class {
    src: string; onended: (() => void) | null = null; onerror: (() => void) | null = null;
    constructor(src: string) { this.src = src; }
    play() { played.push(this.src); return Promise.resolve(); }
    pause() {}
  });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it("plays a sample for each voice and selects on tap", () => {
  const onSelect = vi.fn();
  render(<VoicePicker voices={["marin", "cedar"]} value="marin" onSelect={onSelect} />);
  fireEvent.click(screen.getByRole("button", { name: "پخش نمونهٔ سدار" }));
  expect(played).toEqual(["/voices/cedar.mp3"]);
  expect(screen.getByRole("button", { name: "توقف نمونهٔ سدار" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("radio", { name: /سدار/ }));
  expect(onSelect).toHaveBeenCalledWith("cedar");
  expect(screen.getByRole("radio", { name: /مارین/ })).toHaveAttribute("aria-checked", "true");
});

it("hides models that cannot be chosen yet", async () => {
  vi.spyOn(api, "coachPrefs").mockResolvedValue(prefs);
  const save = vi.spyOn(api, "saveCoachPrefs").mockResolvedValue({ ok: true, ...prefs });
  render(<QueryClientProvider client={new QueryClient()}><AssistantSettings /></QueryClientProvider>);
  fireEvent.click(await screen.findByRole("radio", { name: "زیاد" }));
  expect(screen.queryByRole("radio", { name: /دقیق‌تر/ })).toBeNull();
  await waitFor(() => expect(save).toHaveBeenCalledWith({ realtime_thinking: "high" }));
  expect(save).not.toHaveBeenCalledWith({ assistant_model: "gpt-6.1-sol" });
});
