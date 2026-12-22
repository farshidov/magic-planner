import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "./api";
import { StreamingTranscript, pcm16Base64, startStreamingDictation } from "./liveTranscription";

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe("streaming dictation", () => {
  it("builds the running text from deltas and lets the final transcript replace the draft", () => {
    const transcript = new StreamingTranscript();
    expect(transcript.accept({ type: "conversation.item.input_audio_transcription.delta", delta: " سلام" })).toBe("سلام");
    expect(transcript.accept({ type: "conversation.item.input_audio_transcription.delta", delta: "، فردا" })).toBe("سلام، فردا");
    expect(transcript.accept({ type: "session.created" })).toBeNull();
    expect(transcript.accept({ type: "conversation.item.input_audio_transcription.completed", transcript: "سلام، فردا ساعت ۹" })).toBe("سلام، فردا ساعت ۹");
    expect(transcript.accept({ type: "conversation.item.input_audio_transcription.delta", delta: " بانک" })).toBe("سلام، فردا ساعت ۹ بانک");
  });

  it("encodes 24k mono PCM16", () => {
    const bytes = atob(pcm16Base64(new Float32Array([-1, 0, 1])));
    expect(Array.from(bytes, (character) => character.charCodeAt(0))).toEqual([0, 128, 0, 0, 255, 127]);
  });

  it("stops a stream granted after cancellation without opening a socket", async () => {
    const controller = new AbortController();
    const track = { stop: vi.fn() };
    let release!: (stream: MediaStream) => void;
    const acquire = vi.fn(() => new Promise<MediaStream>((resolve) => { release = resolve; }));
    const socket = vi.fn();
    vi.stubGlobal("WebSocket", socket);
    vi.spyOn(api, "liveTranscriptionStart").mockResolvedValue({ session_id: "late-mic", token: "ephemeral", expires_at: 0, model: "gpt-live-transcribe" });
    const end = vi.spyOn(api, "liveTranscriptionEnd").mockResolvedValue({ ok: true });

    const startup = startStreamingDictation({ acquire, signal: controller.signal, onText: vi.fn() });
    await Promise.resolve();
    expect(acquire).toHaveBeenCalledTimes(1);
    controller.abort();
    release({ getTracks: () => [track] } as unknown as MediaStream);
    await expect(startup).rejects.toMatchObject({ name: "AbortError" });
    expect(track.stop).toHaveBeenCalledOnce();
    expect(socket).not.toHaveBeenCalled();
    expect(end).toHaveBeenCalledExactlyOnceWith("late-mic");
  });

  it("streams audio, shows words as they arrive, and commits on stop", async () => {
    const sent: Array<{ type: string }> = [];
    let socket!: FakeSocket;
    class FakeSocket {
      static OPEN = 1;
      readyState = 1;
      protocols: string[];
      onopen: (() => void) | null = null;
      onmessage: ((event: { data: string }) => void) | null = null;
      onerror: (() => void) | null = null;
      onclose: (() => void) | null = null;
      close = vi.fn();
      constructor(_url: string, protocols: string[]) { socket = this; this.protocols = protocols; setTimeout(() => this.onopen?.(), 0); }
      send(value: string) { sent.push(JSON.parse(value)); }
    }
    let processAudio: ((event: { inputBuffer: { getChannelData: () => Float32Array } }) => void) | null = null;
    class FakeContext {
      sampleRate = 24000;
      state = "running";
      destination = {};
      createMediaStreamSource() { return { connect: vi.fn(), disconnect: vi.fn() }; }
      createScriptProcessor() {
        const node = { connect: vi.fn(), disconnect: vi.fn(), set onaudioprocess(fn: typeof processAudio) { processAudio = fn; }, get onaudioprocess() { return processAudio; } };
        return node;
      }
      close = vi.fn(async () => {});
      resume = vi.fn(async () => {});
    }
    vi.stubGlobal("WebSocket", FakeSocket);
    vi.stubGlobal("AudioContext", FakeContext);
    vi.spyOn(api, "liveTranscriptionStart").mockResolvedValue({ session_id: "live-transcription-1", token: "ephemeral", expires_at: 0, model: "gpt-live-transcribe" });
    const end = vi.spyOn(api, "liveTranscriptionEnd").mockResolvedValue({ ok: true });
    const track = { stop: vi.fn() };
    const texts: string[] = [];
    const dictation = await startStreamingDictation({ onText: (text) => texts.push(text), acquire: async () => ({ getTracks: () => [track] }) as unknown as MediaStream });
    expect(socket.protocols).toEqual(["realtime", "openai-insecure-api-key.ephemeral"]);
    const handler = processAudio as null | ((event: { inputBuffer: { getChannelData: () => Float32Array } }) => void);
    handler?.({ inputBuffer: { getChannelData: () => new Float32Array(4800) } });
    expect(sent[0].type).toBe("input_audio_buffer.append");
    socket.onmessage?.({ data: JSON.stringify({ type: "conversation.item.input_audio_transcription.delta", delta: "خرید" }) });
    socket.onmessage?.({ data: JSON.stringify({ type: "conversation.item.input_audio_transcription.delta", delta: " نان" }) });
    expect(texts.at(-1)).toBe("خرید نان");
    const stopped = dictation.stop();
    expect(sent.at(-1)?.type).toBe("input_audio_buffer.commit");
    socket.onmessage?.({ data: JSON.stringify({ type: "conversation.item.input_audio_transcription.completed", transcript: "خرید نان و شیر" }) });
    await expect(stopped).resolves.toBe("خرید نان و شیر");
    expect(track.stop).toHaveBeenCalled();
    expect(end).toHaveBeenCalledWith("live-transcription-1");
  });
});
