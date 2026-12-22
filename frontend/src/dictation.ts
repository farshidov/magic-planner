export function encodeWav(samples: Float32Array, rate: number): ArrayBuffer {
  const buffer = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(buffer);
  const write = (offset: number, value: string) => { for (let index = 0; index < value.length; index++) view.setUint8(offset + index, value.charCodeAt(index)); };
  write(0, "RIFF"); view.setUint32(4, buffer.byteLength - 8, true); write(8, "WAVE"); write(12, "fmt ");
  view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
  view.setUint32(24, rate, true); view.setUint32(28, rate * 2, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true);
  write(36, "data"); view.setUint32(40, samples.length * 2, true);
  samples.forEach((sample, index) => { const clamped = Math.max(-1, Math.min(1, sample)); view.setInt16(44 + index * 2, clamped < 0 ? clamped * 32768 : clamped * 32767, true); });
  return buffer;
}

export async function toWav(audio: Blob): Promise<Blob> {
  const context = new AudioContext();
  try {
    const decoded = await context.decodeAudioData(await audio.arrayBuffer());
    if (!decoded.length) throw new Error("empty recording");
    const rate = 24000;
    const samples = new Float32Array(Math.min(rate * 60, Math.ceil(decoded.duration * rate)));
    for (let index = 0; index < samples.length; index++) {
      const sourceIndex = Math.min(decoded.length - 1, Math.floor(index * decoded.sampleRate / rate));
      for (let channel = 0; channel < decoded.numberOfChannels; channel++) samples[index] += decoded.getChannelData(channel)[sourceIndex] / decoded.numberOfChannels;
    }
    return new Blob([encodeWav(samples, rate)], { type: "audio/wav" });
  } finally { await context.close(); }
}

export async function startDictation(
  acquire: () => Promise<MediaStream> = () => navigator.mediaDevices.getUserMedia({ audio: true }),
  Recorder: typeof MediaRecorder = MediaRecorder,
) {
  const stream = await acquire();
  let recorder: MediaRecorder;
  try {
    recorder = new Recorder(stream);
  } catch (error) {
    stream.getTracks().forEach((track) => track.stop());
    throw error;
  }
  const chunks: Blob[] = [];
  const started = Date.now();
  let cancelled = false;
  let timer: ReturnType<typeof setTimeout>;
  const result = new Promise<{ audio: Blob; duration: number }>((resolve, reject) => {
    recorder.ondataavailable = (event) => { if (event.data.size) chunks.push(event.data); };
    recorder.onerror = () => { clearTimeout(timer); stream.getTracks().forEach((track) => track.stop()); reject(new Error("recording failed")); };
    recorder.onstop = () => {
      clearTimeout(timer);
      stream.getTracks().forEach((track) => track.stop());
      if (cancelled) { reject(new Error("recording cancelled")); return; }
      resolve({ audio: new Blob(chunks, { type: recorder.mimeType || "audio/webm" }), duration: Math.max(0.01, Math.min(60, (Date.now() - started) / 1000)) });
    };
  });
  try { recorder.start(); } catch (error) { stream.getTracks().forEach((track) => track.stop()); throw error; }
  timer = setTimeout(() => { if (recorder.state !== "inactive") recorder.stop(); }, 60_000);
  return {
    result,
    stop: () => { if (recorder.state !== "inactive") recorder.stop(); return result; },
    cancel: () => { cancelled = true; if (recorder.state !== "inactive") recorder.stop(); },
  };
}
