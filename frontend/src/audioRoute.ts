/**
 * Phone audio routing for live voice, mainly hands-free headsets (Bluetooth HFP, wired with a mic).
 *
 * - iOS Safari moves a Bluetooth headset from music mode to call mode when the mic opens and can
 *   interrupt capture on the way; declaring a call audio session keeps playback and capture together.
 * - Android Chrome often keeps the phone's own mic while playback goes to the headset, so we pick a
 *   headset input by label when one is listed.
 */

const HEADSET = /bluetooth|headset|hands[\s-]?free|airpods|buds|earphone|headphone|هدست/i;

export function isIOS(): boolean {
  if (typeof navigator === "undefined") return false;
  const ua = navigator.userAgent || "";
  return /iP(hone|ad|od)/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1);
}

type AudioSessionNavigator = Navigator & { audioSession?: { type: string } };

/** Safari 16.4+: "play-and-record" while a call runs, "auto" afterwards. No-op elsewhere. */
export function setCallAudioSession(on: boolean) {
  const session = (navigator as AudioSessionNavigator).audioSession;
  if (!session) return;
  try { session.type = on ? "play-and-record" : "auto"; } catch { /* read-only or unsupported */ }
}

export function micLabel(stream: MediaStream | null): string {
  return stream?.getAudioTracks()[0]?.label?.trim() || "";
}

export function looksLikeHeadset(label: string): boolean {
  return HEADSET.test(label);
}

/** A listed headset mic the stream is not using yet; null when it already uses one or none is listed. */
export async function headsetInput(current: MediaStream | null): Promise<MediaDeviceInfo | null> {
  if (typeof navigator.mediaDevices?.enumerateDevices !== "function") return null;
  const track = current?.getAudioTracks()[0];
  if (track && looksLikeHeadset(track.label)) return null;
  try {
    const devices = await navigator.mediaDevices.enumerateDevices();
    const usingId = track?.getSettings?.().deviceId;
    return devices.find((device) =>
      device.kind === "audioinput"
      && Boolean(device.deviceId)
      && device.deviceId !== "default"
      && device.deviceId !== "communications"
      && device.deviceId !== usingId
      && looksLikeHeadset(device.label),
    ) || null;
  } catch {
    return null;
  }
}

/** True when the track's device is no longer listed (headset unplugged or switched off). */
export async function inputGone(track: MediaStreamTrack): Promise<boolean> {
  if (typeof navigator.mediaDevices?.enumerateDevices !== "function") return false;
  const id = track.getSettings?.().deviceId;
  if (!id || id === "default") return false;
  try {
    const inputs = (await navigator.mediaDevices.enumerateDevices()).filter((device) => device.kind === "audioinput");
    return inputs.length > 0 && !inputs.some((device) => device.deviceId === id);
  } catch {
    return false;
  }
}

/** Keep the screen awake (iOS stops web mic capture once the screen locks). Returns a release function. */
export function keepScreenOn(): () => void {
  if (!("wakeLock" in navigator) || !navigator.wakeLock) return () => undefined;
  let sentinel: WakeLockSentinel | null = null;
  let stopped = false;
  const grab = () => {
    if (stopped || document.visibilityState !== "visible" || (sentinel && !sentinel.released)) return;
    navigator.wakeLock.request("screen").then(
      (lock) => { if (stopped) void lock.release().catch(() => undefined); else sentinel = lock; },
      () => undefined,
    );
  };
  grab();
  document.addEventListener("visibilitychange", grab);
  return () => {
    stopped = true;
    document.removeEventListener("visibilitychange", grab);
    if (sentinel && !sentinel.released) void sentinel.release().catch(() => undefined);
    sentinel = null;
  };
}
