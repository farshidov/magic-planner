/**
 * Streaming dictation: words appear while you speak.
 *
 * The server mints a short-lived credential for a transcription-only Realtime session
 * (`gpt-live-transcribe`, Persian, no turn detection). The browser streams 24 kHz PCM16 over a
 * WebSocket and receives `conversation.item.input_audio_transcription.delta` events as it goes;
 * `stop()` commits the buffer and waits briefly for the final `...completed` transcript.
 */
import { api } from "./api";

type TranscriptEvent = { type?: string; delta?: string; transcript?: string; error?: { message?: string } };

export function pcm16Base64(samples: Float32Array): string {
  const buffer = new ArrayBuffer(samples.length * 2);
  const view = new DataView(buffer);
  samples.forEach((sample, index) => {
    const value = Math.max(-1, Math.min(1, sample));
    view.setInt16(index * 2, value < 0 ? value * 32768 : value * 32767, true);
  });
  let bytes = "";
  const data = new Uint8Array(buffer);
  for (let index = 0; index < data.length; index++) bytes += String.fromCharCode(data[index]);
  return btoa(bytes);
}

/** Running transcript built from streamed deltas; the final transcript replaces the draft. */
export class StreamingTranscript {
  private committed = "";
  private draft = "";
  accept(event: TranscriptEvent): string | null {
    if (event.type === "conversation.item.input_audio_transcription.delta" && typeof event.delta === "string") {
      this.draft += event.delta;
      return this.text();
    }
    if (event.type === "conversation.item.input_audio_transcription.completed" && typeof event.transcript === "string") {
      this.committed = [this.committed, event.transcript.trim()].filter(Boolean).join(" ");
      this.draft = "";
      return this.text();
    }
    return null;
  }
  text() { return [this.committed, this.draft.trim()].filter(Boolean).join(" ").replace(/\s+/g, " ").trim(); }
}

export interface StreamingDictation {
  /** Commit what was said and resolve with the final text (falls back to the streamed draft). */
  stop: () => Promise<string>;
  /** Drop everything without waiting. */
  cancel: () => void;
}

export function liveDictationSupported(): boolean {
  return typeof WebSocket !== "undefined" && typeof AudioContext !== "undefined" && Boolean(navigator.mediaDevices?.getUserMedia);
}

export async function startStreamingDictation(options: {
  onText: (text: string) => void;
  onFailure?: () => void;
  acquire?: () => Promise<MediaStream>;
  signal?: AbortSignal;
}): Promise<StreamingDictation> {
  const { signal } = options;
  signal?.throwIfAborted();
  const live = await api.liveTranscriptionStart();
  let stream: MediaStream | null = null;
  let socket: WebSocket | null = null;
  let rejectConnection: ((error: Error) => void) | null = null;
  const transcript = new StreamingTranscript();
  let context: AudioContext | null = null;
  let source: MediaStreamAudioSourceNode | null = null;
  let processor: ScriptProcessorNode | null = null;
  let closed = false;
  let sentSamples = 0;
  let finalWaiter: ((text: string) => void) | null = null;

  const cleanup = () => {
    if (closed) return;
    closed = true;
    signal?.removeEventListener("abort", cleanup);
    rejectConnection?.(new Error("transcription canceled"));
    if (processor) { processor.onaudioprocess = null; processor.disconnect(); }
    source?.disconnect();
    if (context) void context.close().catch(() => undefined);
    stream?.getTracks().forEach((track) => track.stop());
    try { socket?.close(); } catch { /* closed */ }
    if (finalWaiter) finalWaiter(transcript.text());
    void api.liveTranscriptionEnd(live.session_id).catch(() => undefined);
  };

  signal?.addEventListener("abort", cleanup, { once: true });
  try {
    signal?.throwIfAborted();
    stream = await (options.acquire ?? (() => navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } })))();
    if (signal?.aborted) {
      // Permission may resolve after cancel and after cleanup already ran.
      stream.getTracks().forEach((track) => track.stop());
      signal.throwIfAborted();
    }
    const connection = new WebSocket("wss://api.openai.com/v1/realtime?intent=transcription", ["realtime", `openai-insecure-api-key.${live.token}`]);
    socket = connection;
    await new Promise<void>((resolve, reject) => {
      const fail = (error: Error) => { window.clearTimeout(timer); reject(error); };
      const timer = window.setTimeout(() => fail(new Error("transcription connection timeout")), 10_000);
      rejectConnection = fail;
      connection.onopen = () => { window.clearTimeout(timer); resolve(); };
      connection.onerror = () => fail(new Error("transcription connection failed"));
      connection.onclose = () => fail(new Error("transcription connection closed"));
    });
    rejectConnection = null;
    signal?.throwIfAborted();

    connection.onmessage = (message) => {
      let event: TranscriptEvent;
      try { event = JSON.parse(String(message.data)) as TranscriptEvent; } catch { return; }
      if (event.type === "error") { if (finalWaiter) finalWaiter(transcript.text()); else { cleanup(); options.onFailure?.(); } return; }
      const text = transcript.accept(event);
      if (text !== null) options.onText(text);
      if (event.type === "conversation.item.input_audio_transcription.completed" && finalWaiter) finalWaiter(transcript.text());
    };
    connection.onerror = () => { if (!closed) { cleanup(); options.onFailure?.(); } };
    connection.onclose = () => { if (!closed && !finalWaiter) { cleanup(); options.onFailure?.(); } };

    // Hardware rate (16 kHz on a Bluetooth headset in call mode): Safari's own resampling of a
    // forced rate garbles or silences the mic. The loop below converts any rate to 24 kHz.
    context = new AudioContext();
    if (context.state === "suspended") await context.resume();
    signal?.throwIfAborted();
    if (closed) throw new Error("transcription connection closed");
    source = context.createMediaStreamSource(stream);
    processor = context.createScriptProcessor(4096, 1, 1);
    const sourceRate = context.sampleRate;
    let position = 0;
    processor.onaudioprocess = (event) => {
      if (closed || connection.readyState !== WebSocket.OPEN) return;
      const input = event.inputBuffer.getChannelData(0);
      const output: number[] = [];
      while (position < input.length) { output.push(input[Math.floor(position)]); position += sourceRate / 24000; }
      position -= input.length;
      if (output.length && sentSamples < 24000 * 120) {
        sentSamples += output.length;
        connection.send(JSON.stringify({ type: "input_audio_buffer.append", audio: pcm16Base64(Float32Array.from(output)) }));
      }
    };
    source.connect(processor);
    processor.connect(context.destination);

    return {
      stop: () => new Promise<string>((resolve) => {
        if (closed) { resolve(transcript.text()); return; }
        if (processor) processor.onaudioprocess = null;
        const finish = (text: string) => { window.clearTimeout(timer); finalWaiter = null; cleanup(); resolve(text); };
        const timer = window.setTimeout(() => finish(transcript.text()), 3000);
        finalWaiter = finish;
        if (sentSamples >= 2400 && connection.readyState === WebSocket.OPEN) connection.send(JSON.stringify({ type: "input_audio_buffer.commit" }));
        else finish(transcript.text());
      }),
      cancel: cleanup,
    };
  } catch (error) {
    cleanup();
    throw error;
  }
}
