import { describe, expect, it, vi } from "vitest";
import { encodeWav, startDictation } from "./dictation";

describe("dictation recording", () => {
  it("encodes mono PCM samples as a valid WAV", () => {
    const wav = encodeWav(new Float32Array([-1, 0, 1]), 24000);
    const data = new DataView(wav);
    expect(data.getUint32(24, true)).toBe(24000);
    expect(data.getUint16(22, true)).toBe(1);
    expect(data.getUint32(40, true)).toBe(6);
    expect(data.getInt16(44, true)).toBe(-32768);
    expect(data.getInt16(48, true)).toBe(32767);
  });
  it("releases microphone tracks when stopped and returns editable audio", async () => {
    const stopTrack = vi.fn();
    const stream = { getTracks: () => [{ stop: stopTrack }] } as unknown as MediaStream;
    const stop = vi.fn();
    class Recorder {
      state = "inactive";
      mimeType = "audio/webm";
      ondataavailable: ((event: { data: Blob }) => void) | null = null;
      onstop: (() => void) | null = null;
      onerror: (() => void) | null = null;
      start() { this.state = "recording"; }
      stop() { stop(); this.state = "inactive"; this.ondataavailable?.({ data: new Blob(["audio"], { type: this.mimeType }) }); this.onstop?.(); }
    }
    const session = await startDictation(async () => stream, Recorder as unknown as typeof MediaRecorder);
    const result = await session.stop();
    expect(result.audio.size).toBeGreaterThan(0);
    expect(stop).toHaveBeenCalledOnce();
    expect(stopTrack).toHaveBeenCalledOnce();
  });
});
