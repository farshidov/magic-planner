import { afterEach, expect, it, vi } from "vitest";
import { headsetInput, inputGone, isIOS, looksLikeHeadset, setCallAudioSession } from "./audioRoute";

function stream(label: string, deviceId = "") {
  const track = { label, getSettings: () => ({ deviceId }) };
  return { getAudioTracks: () => [track] } as unknown as MediaStream;
}

function devices(list: Array<{ deviceId: string; label: string; kind?: string }>) {
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { enumerateDevices: vi.fn(async () => list.map((d) => ({ kind: "audioinput", ...d }))) } });
}

afterEach(() => { vi.restoreAllMocks(); Reflect.deleteProperty(navigator, "audioSession"); });

it("recognises headset labels", () => {
  expect(looksLikeHeadset("AirPods Pro")).toBe(true);
  expect(looksLikeHeadset("Bluetooth hands-free")).toBe(true);
  expect(looksLikeHeadset("Galaxy Buds2")).toBe(true);
  expect(looksLikeHeadset("iPhone Microphone")).toBe(false);
});

it("offers a headset input only when the stream is not already on one", async () => {
  devices([{ deviceId: "default", label: "Default" }, { deviceId: "mic", label: "Phone microphone" }, { deviceId: "bt", label: "Bluetooth headset" }]);
  expect((await headsetInput(stream("Phone microphone", "mic")))?.deviceId).toBe("bt");
  expect(await headsetInput(stream("Bluetooth headset", "bt"))).toBeNull();
  devices([{ deviceId: "mic", label: "Phone microphone" }]);
  expect(await headsetInput(stream("Phone microphone", "mic"))).toBeNull();
});

it("notices when the mic's device is no longer listed", async () => {
  devices([{ deviceId: "mic", label: "Phone microphone" }]);
  const track = { getSettings: () => ({ deviceId: "bt" }) } as unknown as MediaStreamTrack;
  expect(await inputGone(track)).toBe(true);
  expect(await inputGone({ getSettings: () => ({ deviceId: "mic" }) } as unknown as MediaStreamTrack)).toBe(false);
});

it("declares a call audio session where Safari supports it", () => {
  const session = { type: "auto" };
  Object.defineProperty(navigator, "audioSession", { configurable: true, value: session });
  setCallAudioSession(true);
  expect(session.type).toBe("play-and-record");
  setCallAudioSession(false);
  expect(session.type).toBe("auto");
});

it("detects iPhone and iPadOS desktop-mode user agents", () => {
  vi.spyOn(navigator, "userAgent", "get").mockReturnValue("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X)");
  expect(isIOS()).toBe(true);
  vi.spyOn(navigator, "userAgent", "get").mockReturnValue("Mozilla/5.0 (Linux; Android 14)");
  expect(isIOS()).toBe(false);
});
