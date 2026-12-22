/** OpenAI Realtime over WebRTC. SDP is exchanged with our API; the key never ships. */

/**
 * Wait for ICE gathering (no trickle: the offer we post carries the candidates).
 * With `untilRelay`, stop shortly after the first TURN relay candidate: a blocked TCP/TLS relay
 * would otherwise hold gathering open until the timeout.
 */
export async function waitForIce(pc: RTCPeerConnection, ms = 2500, opts: { untilRelay?: boolean } = {}): Promise<void> {
  if (pc.iceGatheringState === "complete") return;
  await new Promise<void>((resolve) => {
    let grace: number | null = null;
    const done = () => {
      window.clearTimeout(t);
      if (grace !== null) window.clearTimeout(grace);
      pc.removeEventListener("icegatheringstatechange", onChange);
      pc.removeEventListener("icecandidate", onCandidate);
      resolve();
    };
    const t = window.setTimeout(done, ms);
    const onChange = () => {
      if (pc.iceGatheringState === "complete") done();
    };
    const onCandidate = (event: RTCPeerConnectionIceEvent) => {
      if (!opts.untilRelay || grace !== null) return;
      if (/ typ relay /.test(event.candidate?.candidate || "")) grace = window.setTimeout(done, 500);
    };
    pc.addEventListener("icegatheringstatechange", onChange);
    pc.addEventListener("icecandidate", onCandidate);
  });
}

export function muteOutbound(stream: MediaStream | null, mute: boolean) {
  stream?.getAudioTracks().forEach((t) => {
    t.enabled = !mute;
  });
}

export function sendEvent(dc: RTCDataChannel | null, ev: Record<string, unknown>) {
  if (!dc || dc.readyState !== "open") return;
  dc.send(JSON.stringify(ev));
}

export function sessionUpdate(
  dc: RTCDataChannel | null,
  session: Record<string, unknown>,
  liveProtocol = false,
) {
  if (liveProtocol) {
    sendEvent(dc, {
      type: "session.instructions.append",
      delegation_id: null,
      content: session.instructions,
    });
    return;
  }
  sendEvent(dc, { type: "session.update", session: { type: "realtime", ...session } });
}

export function functionOutput(dc: RTCDataChannel | null, callId: string, output: unknown, liveProtocol = false) {
  if (liveProtocol) {
    sendEvent(dc, {
      type: "response.item.create",
      item: {
        type: "function_call_output",
        call_id: callId,
        output: typeof output === "string" ? output : JSON.stringify(output),
      },
    });
    sendEvent(dc, { type: "response.create" });
    return;
  }
  sendEvent(dc, {
    type: "conversation.item.create",
    item: {
      type: "function_call_output",
      call_id: callId,
      output: typeof output === "string" ? output : JSON.stringify(output),
    },
  });
  sendEvent(dc, { type: "response.create" });
}

export function userText(dc: RTCDataChannel | null, text: string) {
  sendEvent(dc, {
    type: "conversation.item.create",
    item: {
      type: "message",
      role: "user",
      content: [{ type: "input_text", text }],
    },
  });
  sendEvent(dc, { type: "response.create" });
}

export type RealtimeServerEvent = {
  type?: string;
  transcript?: string;
  delta?: string;
  /** GPT-Live transcript timing (ms on that stream's clock). */
  start_ms?: number;
  end_ms?: number;
  name?: string;
  call_id?: string;
  arguments?: string;
  error?: { message?: string; code?: string };
  response?: { id?: string; model?: string; usage?: Record<string, unknown>; output?: Array<{ type?: string; name?: string; call_id?: string; arguments?: string }> };
  item?: { content?: Array<{ transcript?: string; type?: string }>; role?: string; type?: string; name?: string; call_id?: string; arguments?: string };
  usage?: Record<string, number>;
  session?: { usage?: Record<string, number> };
  event?: { type?: string; delta?: string; transcript?: string; item?: RealtimeServerEvent["item"]; response?: RealtimeServerEvent["response"] };
  delegation_id?: string;
  delegation?: { id?: string; target?: string };
};
