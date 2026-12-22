import "@testing-library/jest-dom/vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api } from "../api";
import { personalApi, type InterviewSession } from "../personal";
import { Assistant, describeDraft } from "./Assistant";

it("shows note changes, clearing and measurement units before confirmation", () => {
  const patch = (fields: Record<string, unknown>) => describeDraft({
    draft_id: "draft", kind: "coach", proposal: { action: "patch", item_title: "کتاب", fields },
  }).changes;
  expect(patch({ body: "چاپ اول\nچاپ دوم" })).toEqual(["یادداشت: چاپ اول\nچاپ دوم"]);
  expect(patch({ body: "" })).toEqual(["یادداشت پاک می‌شود"]);
  expect(patch({ metric_unit: "نسخه", metric_target: 300 })).toEqual(["هدف عددی: ۳۰۰ نسخه"]);
  expect(patch({ metric_unit: "جلد" })).toEqual(["واحد: جلد"]);
  expect(patch({ theme: "سلامت", okr_status: "active" })).toEqual(["تم: سلامت", "وضعیت نتیجه: فعال"]);
});

it("distinguishes a standalone project and displays its note", () => {
  const draft = describeDraft({
    draft_id: "draft", kind: "coach",
    proposal: { action: "create", title: "غرفه", okr_level: "initiative", is_project: true, body: "افتتاح" },
  });
  expect(draft.kicker).toContain("پروژهٔ مستقل");
  expect(draft.changes).toContain("یادداشت: افتتاح");
});

vi.mock("../permissions", () => ({ requestMic: vi.fn(async () => "granted"), micErrorFa: vi.fn(() => "دسترسی میکروفون رد شد.") }));

let receive: (event: { data: string }) => void;
let send: ReturnType<typeof vi.fn>;
type FakeTrack = { enabled: boolean; muted: boolean; readyState: string; label: string; kind: string; stop: ReturnType<typeof vi.fn>; addEventListener: (type: string, fn: () => void) => void; removeEventListener: ReturnType<typeof vi.fn>; fire: (type: string) => void };
let track: FakeTrack;
let replaceTrack: ReturnType<typeof vi.fn>;

function fakeTrack(label = ""): FakeTrack {
  const listeners: Record<string, Array<() => void>> = {};
  return {
    enabled: true, muted: false, readyState: "live", label, kind: "audio", stop: vi.fn(),
    addEventListener: (type, fn) => { (listeners[type] ||= []).push(fn); },
    removeEventListener: vi.fn(),
    fire: (type) => { (listeners[type] || []).forEach((fn) => fn()); },
  };
}
let addTransceiver: ReturnType<typeof vi.fn>;
let pcConfigs: RTCConfiguration[];

function session(overrides: Partial<InterviewSession> = {}): InterviewSession {
  return {
    id: "iv-1", trigger: "user_requested", state: "interviewing", selected_source_ids: ["work_items"], source_selection_revision: 1,
    available_sources: [], selected_modules: [], modules_proposed: [], module_catalog: [], question_count: 0, question_limit: 14,
    active_elapsed_seconds: 0, time_limit_seconds: 900, current_question: null, summary: null, profile_revision: 1, revision: 2, job: null,
    mode: "live", covered: [], noted: [], use_existing_data: true, ...overrides,
  };
}

function sent() {
  return send.mock.calls.map(([raw]) => JSON.parse(String(raw)) as { type: string; item?: { type: string; call_id?: string; output?: string; role?: string; content?: Array<{ text: string }> }; content?: string });
}

function emit(event: Record<string, unknown>) { act(() => receive({ data: JSON.stringify(event) })); }

function toolCall(callId: string, name: string, args: unknown) {
  emit({ type: "response.event", delegation_id: "del-1", event: { type: "response.output_item.done", item: { type: "function_call", call_id: callId, name, arguments: JSON.stringify(args) } } });
}

beforeEach(() => {
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  Object.defineProperty(HTMLElement.prototype, "scrollTo", { configurable: true, value: vi.fn() });
  track = fakeTrack();
  const stream = { getTracks: () => [track], getAudioTracks: () => [track] };
  replaceTrack = vi.fn(async () => {});
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: vi.fn(async () => stream) } });
  send = vi.fn();
  addTransceiver = vi.fn();
  const channel = { readyState: "open", send, close: vi.fn(), addEventListener: (type: string, listener: typeof receive) => { if (type === "message") receive = listener; } };
  pcConfigs = [];
  vi.stubGlobal("RTCPeerConnection", class {
    constructor(config: RTCConfiguration) { pcConfigs.push(config); }
    iceGatheringState = "complete";
    localDescription: RTCSessionDescriptionInit | null = null;
    connectionState = "connected";
    close = vi.fn();
    addTrack = vi.fn();
    getSenders = () => [{ track, replaceTrack }];
    addTransceiver = addTransceiver;
    createDataChannel = () => channel;
    createOffer = async () => ({ type: "offer", sdp: "offer-sdp" });
    setLocalDescription = async (description: RTCSessionDescriptionInit) => { this.localDescription = description; };
    setRemoteDescription = vi.fn(async () => {});
  });
  vi.spyOn(api, "coachRealtimeIce").mockResolvedValue({ ice_servers: [], ttl: 0 });
  vi.spyOn(api, "coachRealtime").mockResolvedValue({ sdp: "answer-sdp", session_id: "live-9" });
  vi.spyOn(api, "coachRealtimeEnd").mockResolvedValue({ ok: true, session_id: "live-9", status: "usage_unconfirmed", duration_seconds: 1, cost_microusd: 0, usage_source: "server_timed" });
  vi.spyOn(personalApi, "startLiveInterview").mockResolvedValue(session());
  vi.spyOn(api, "coachSession").mockResolvedValue({ pending_draft: null } as unknown as Awaited<ReturnType<typeof api.coachSession>>);
});

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

async function openLive() {
  render(<Assistant open onClose={() => {}} />);
  await waitFor(() => expect(api.coachRealtime).toHaveBeenCalledWith(expect.objectContaining({ interview_session_id: "iv-1" })));
  emit({ type: "session.started" });
  await screen.findByTestId("assistant-timer");
}

it("starts a live interview, connects GPT-Live and streams the spoken transcript", async () => {
  await openLive();
  emit({ type: "session.output_transcript.delta", delta: "سلام! این روزها " });
  emit({ type: "session.output_transcript.delta", delta: "حول چه چیزهایی می‌چرخی؟" });
  expect(await screen.findByText("سلام! این روزها حول چه چیزهایی می‌چرخی؟")).toBeInTheDocument();
  emit({ type: "session.input_transcript.delta", delta: "درس و کار" });
  emit({ type: "session.delegation.created", delegation: { id: "del-1", target: "responses" } });
  expect(screen.getByText("درس و کار")).toBeInTheDocument();
  expect(screen.getByText("در حال بررسی…")).toBeInTheDocument();
});

it("relays a delegated tool call to the server and returns its output to GPT-Live", async () => {
  const tool = vi.spyOn(personalApi, "interviewTool").mockResolvedValue({
    output: { shown: true, question_id: "c1" },
    session: session({ current_question: { question_id: "c1", module: "time_energy", text: "بهترین ساعت تمرکز؟", answer_mode: "single_choice_with_free_text", options: [{ key: "o1", label: "صبح زود" }, { key: "o2", label: "شب" }], allow_skip: true } }),
  });
  await openLive();
  toolCall("call-1", "show_choices", { category: "time_energy", prompt: "بهترین ساعت تمرکز؟", mode: "single", options: ["صبح زود", "شب"] });
  toolCall("call-1", "show_choices", {});
  await waitFor(() => expect(tool).toHaveBeenCalledTimes(1));
  expect(tool).toHaveBeenCalledWith("iv-1", { live_session_id: "live-9", call_id: "call-1", name: "show_choices", arguments: expect.objectContaining({ mode: "single" }) });
  await waitFor(() => expect(sent().some((event) => event.type === "response.item.create" && event.item?.type === "function_call_output" && event.item.call_id === "call-1")).toBe(true));
  expect(sent().some((event) => event.type === "response.create")).toBe(true);

  // One tap on a single-choice chip answers through the delegated backend as a user message.
  fireEvent.click(await screen.findByRole("radio", { name: /شب/ }));
  const message = sent().find((event) => event.type === "response.item.create" && event.item?.type === "message");
  expect(message?.item?.content?.[0].text).toBe("انتخاب: شب");
  expect(screen.queryByTestId("voice-interview-choices")).toBeNull();
});

it("sends typed text to the delegated backend", async () => {
  await openLive();
  fireEvent.change(screen.getByPlaceholderText("بگو یا بنویس…"), { target: { value: "دو پروژه دارم" } });
  fireEvent.click(screen.getByRole("button", { name: "ارسال" }));
  const message = sent().find((event) => event.type === "response.item.create" && event.item?.role === "user");
  expect(message?.item?.content?.[0].text).toBe("دو پروژه دارم");
});

it("shows noted facts as chips and forgets one on ✕", async () => {
  vi.spyOn(personalApi, "interviewTool").mockResolvedValue({ output: { noted: [] }, session: session({ noted: [{ card_id: "card-1", title: "درس ارشد", kind: "context", category: "roles_areas" }], covered: ["roles_areas"] }) });
  const forget = vi.spyOn(personalApi, "forgetInterviewNote").mockResolvedValue(session({ noted: [] }));
  await openLive();
  toolCall("call-2", "note_facts", { facts: [] });
  expect(await screen.findByText("درس ارشد")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "حذف درس ارشد" }));
  await waitFor(() => expect(forget).toHaveBeenCalledWith("iv-1", "card-1"));
  expect(sent().some((event) => event.type === "session.thinking.append" && event.content?.includes("درس ارشد"))).toBe(true);
});

it("finish opens the summary; save confirms only accepted cards", async () => {
  const cards = [
    { card_id: "g1", kind: "goal_tree", subject_id: null, field_key: "goal_tree", title: "پایان‌نامه", value: { title: "پایان‌نامه", start_on: null, end_on: null, key_results: [{ title: "فصل نوشته‌شده", target: 5, unit: "فصل" }], initiatives: [] }, source_refs: [], source_kind: "explicit" },
    { card_id: "r1", kind: "routine", subject_id: null, field_key: "routine", title: "مرور هفتگی", value: { title: "مرور هفتگی", recurrence: "weekly", remind_time: "20:00" }, source_refs: [], source_kind: "explicit" },
  ];
  vi.spyOn(personalApi, "interviewTool").mockResolvedValue({ output: { finished: true }, session: session({ state: "summary_review", summary: { cards, unresolved_questions: [] }, revision: 7 }) });
  const confirm = vi.spyOn(personalApi, "confirmInterview").mockResolvedValue(session({ state: "confirmed" }));
  const onDone = vi.fn();
  render(<Assistant open onClose={() => {}} onDone={onDone} />);
  await waitFor(() => expect(api.coachRealtime).toHaveBeenCalled());
  emit({ type: "session.started" });
  toolCall("call-3", "finish", { reason: "covered" });
  expect(await screen.findByTestId("voice-interview-summary")).toBeInTheDocument();
  expect(screen.getByText(/هدف ۵ فصل/)).toBeInTheDocument();
  expect(track.enabled).toBe(false);
  fireEvent.click(screen.getAllByRole("checkbox")[1]);
  fireEvent.click(screen.getByRole("button", { name: /ذخیرهٔ ۱ مورد/ }));
  await waitFor(() => expect(confirm).toHaveBeenCalledWith("iv-1", { expected_revision: 7, edits: { g1: { value: cards[0].value, accepted: true }, r1: { value: cards[1].value, accepted: false } } }));
  expect(onDone).toHaveBeenCalled();
  expect(await screen.findByText(/ذخیره شد/)).toBeInTheDocument();
});

it("toggles data consent and tells GPT-Live quietly", async () => {
  const consent = vi.spyOn(personalApi, "setInterviewConsent").mockResolvedValue(session({ use_existing_data: false, selected_source_ids: [] }));
  await openLive();
  fireEvent.click(screen.getByRole("button", { name: "از داده‌های فعلی‌ام استفاده نکن" }));
  await waitFor(() => expect(consent).toHaveBeenCalledWith("iv-1", false));
  expect(await screen.findByRole("button", { name: "داده‌های فعلی خوانده نمی‌شود · برگرداندن" })).toBeInTheDocument();
  expect(sent().some((event) => event.type === "session.thinking.append" && event.content?.includes("برداشت"))).toBe(true);
});

it("still connects for typing when the microphone is denied", async () => {
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: vi.fn(async () => { throw Object.assign(new Error("denied"), { name: "NotAllowedError" }); }) } });
  render(<Assistant open onClose={() => {}} />);
  await waitFor(() => expect(api.coachRealtime).toHaveBeenCalled());
  expect(addTransceiver).toHaveBeenCalledWith("audio", { direction: "recvonly" });
  expect(await screen.findByText(/می‌توانید بنویسید/)).toBeInTheDocument();
});

function bubbleTexts() {
  return Array.from(screen.getByTestId("voice-interview-log").querySelectorAll(":scope > div.rounded-2xl")).map((node) => node.textContent);
}

it("keeps back-and-forth turns in order even without transcript done events", async () => {
  let clock = 1_000_000;
  vi.spyOn(Date, "now").mockImplementation(() => clock);
  await openLive();
  emit({ type: "session.output_transcript.delta", delta: "سلام! ", start_ms: 0, end_ms: 300 });
  clock += 200;
  emit({ type: "session.output_transcript.delta", delta: "چطوری؟", start_ms: 300, end_ms: 700 });
  clock += 1500;
  emit({ type: "session.input_transcript.delta", delta: "خوبم ", start_ms: 2000, end_ms: 2300 });
  clock += 150;
  emit({ type: "session.input_transcript.delta", delta: "مرسی", start_ms: 2300, end_ms: 2600 });
  clock += 700;
  emit({ type: "session.output_transcript.delta", delta: "عالی. ", start_ms: 900, end_ms: 1200 });
  clock += 150;
  emit({ type: "session.output_transcript.delta", delta: "از کار بگو.", start_ms: 1200, end_ms: 1500 });
  expect(bubbleTexts()).toEqual(["سلام! چطوری؟", "خوبم مرسی", "عالی. از کار بگو."]);
});

it("does not split overlapping speech into word-by-word bubbles", async () => {
  let clock = 2_000_000;
  vi.spyOn(Date, "now").mockImplementation(() => clock);
  await openLive();
  const words = ["می‌گه ", "جریان ", "مهارت‌ها ", "باید ", "بین"];
  emit({ type: "session.output_transcript.delta", delta: "این جریان " });
  words.forEach((word, index) => {
    clock += 120;
    emit({ type: "session.input_transcript.delta", delta: word });
    clock += 120;
    emit({ type: "session.output_transcript.delta", delta: `بخش${index} ` });
  });
  const texts = bubbleTexts();
  expect(texts).toHaveLength(2);
  expect(texts[1]).toBe("می‌گه جریان مهارت‌ها باید بین");
});

it("stays where the reader scrolled and offers a jump to new text", async () => {
  await openLive();
  const log = screen.getByTestId("voice-interview-log");
  Object.defineProperty(log, "scrollHeight", { configurable: true, value: 2000 });
  Object.defineProperty(log, "clientHeight", { configurable: true, value: 500 });
  log.scrollTop = 200;
  fireEvent.scroll(log);
  const scrollTo = log.scrollTo as ReturnType<typeof vi.fn>;
  scrollTo.mockClear();
  emit({ type: "session.output_transcript.delta", delta: "پیام تازه از مدل" });
  expect(scrollTo).not.toHaveBeenCalled();
  fireEvent.click(await screen.findByRole("button", { name: /پیام تازه/ }));
  expect(scrollTo).toHaveBeenCalledWith(expect.objectContaining({ top: 2000 }));
  expect(screen.queryByRole("button", { name: /پیام تازه/ })).toBeNull();
});

it("shows a standalone project card in the summary", async () => {
  const cards = [{ card_id: "p1", kind: "project", subject_id: null, field_key: "project", title: "اسباب‌کشی",
    value: { title: "اسباب‌کشی", priority: "high", due_on: null, done_when: "همه‌چیز چیده شده", first_steps: ["گرفتن کارتن", "رزرو وانت"] }, source_refs: [], source_kind: "explicit" }];
  vi.spyOn(personalApi, "interviewTool").mockResolvedValue({ output: { finished: true }, session: session({ state: "summary_review", summary: { cards, unresolved_questions: [] }, revision: 3 }) });
  await openLive();
  toolCall("call-9", "finish", { reason: "covered" });
  expect(await screen.findByText("پروژه (بدون نیاز به هدف)")).toBeInTheDocument();
  expect(screen.getByText(/اولویت زیاد/)).toBeInTheDocument();
  expect(screen.getByText("تمام‌شده یعنی: همه‌چیز چیده شده")).toBeInTheDocument();
  expect(screen.getByText("قدم‌های اول: گرفتن کارتن، رزرو وانت")).toBeInTheDocument();
});

it("retries a failed start once quietly, then connects", async () => {
  vi.mocked(personalApi.startLiveInterview).mockRejectedValueOnce(new TypeError("Load failed"));
  render(<Assistant open onClose={() => {}} />);
  await waitFor(() => expect(api.coachRealtime).toHaveBeenCalledWith(expect.objectContaining({ interview_session_id: "iv-1" })));
  expect(personalApi.startLiveInterview).toHaveBeenCalledTimes(2);
});

it("explains a network failure and lets the user try again", async () => {
  vi.mocked(personalApi.startLiveInterview).mockRejectedValueOnce(new TypeError("Load failed")).mockRejectedValueOnce(new TypeError("Load failed"));
  render(<Assistant open onClose={() => {}} />);
  expect(await screen.findByText(/به سرور نرسیدیم/)).toBeInTheDocument();
  const retry = screen.getByRole("button", { name: "تلاش دوباره" });
  expect(retry).toBeEnabled();
  fireEvent.click(retry);
  await waitFor(() => expect(api.coachRealtime).toHaveBeenCalled());
});

it("names server errors by status", async () => {
  const { startErrorFa } = await import("./Assistant");
  expect(startErrorFa(Object.assign(new Error("Forbidden"), { status: 403 }))).toBe("دستیار باز نشد (403).");
  expect(startErrorFa(Object.assign(new Error("x"), { status: 502 }))).toMatch(/خطای سرور \(502\)/);
  expect(startErrorFa(new Error("start_timeout"))).toMatch(/دیر جواب داد/);
});

it("shows an assistant draft as a card, mutes the mic, and confirms it only on تأیید", async () => {
  vi.spyOn(personalApi, "startLiveInterview").mockResolvedValue(session({ purpose: "assistant" }));
  const draft = { draft_id: "d-1", kind: "coach", proposal: { action: "create", title: "خرید کارتن", okr_level: "task", due_on: "2026-12-01", reasoning: "برای اسباب‌کشی" }, needs_confirm: true };
  vi.spyOn(personalApi, "interviewTool").mockResolvedValue({ output: { ok: true, draft }, session: session({ purpose: "assistant" }) });
  const apply = vi.spyOn(api, "applyDraft").mockResolvedValue({} as never);
  const onDone = vi.fn();
  render(<Assistant open onClose={() => {}} onDone={onDone} />);
  await waitFor(() => expect(api.coachRealtime).toHaveBeenCalled());
  emit({ type: "session.started" });
  expect(await screen.findByRole("heading", { name: "دستیار" })).toBeInTheDocument();
  toolCall("call-w", "propose_work", { action: "create" });
  const card = await screen.findByTestId("assistant-hold");
  expect(card).toHaveTextContent("وظیفه تازه");
  expect(card).toHaveTextContent("خرید کارتن");
  expect(card.querySelector('[data-meta="date"]')).not.toBeNull();
  expect(track.enabled).toBe(false);
  expect(apply).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "تأیید" }));
  await waitFor(() => expect(apply).toHaveBeenCalledWith("d-1", draft.proposal, expect.any(String)));
  expect(onDone).toHaveBeenCalled();
  expect(await screen.findByText(/ذخیره شد: وظیفه تازه/)).toBeInTheDocument();
  expect(sent().some((event) => event.type === "response.item.create" && event.item?.content?.[0].text?.includes("تأیید کردم"))).toBe(true);
});

it("sends a prompt from elsewhere in the app once the call is live", async () => {
  render(<Assistant open initialPrompt="«اسباب‌کشی» را به وظیفه‌ها بشکن." onClose={() => {}} />);
  await waitFor(() => expect(api.coachRealtime).toHaveBeenCalled());
  emit({ type: "session.started" });
  await waitFor(() => expect(sent().some((event) => event.item?.content?.[0].text === "«اسباب‌کشی» را به وظیفه‌ها بشکن.")).toBe(true));
});


it("relays delegate token usage without showing prices, and ends the call with a big red button", async () => {
  const relay = vi.spyOn(personalApi, "relayUsage").mockResolvedValue({ totals: { input_tokens: 1800, output_tokens: 300, cost_microusd: 400, responses: 1 } });
  await openLive();
  expect(screen.getByTestId("assistant-timer")).toBeInTheDocument();
  emit({ type: "response.event", delegation_id: "del-1", event: { type: "response.completed", response: { id: "resp_1", model: "gpt-6-luna", usage: { input_tokens: 1800, output_tokens: 300 } } } });
  await waitFor(() => expect(relay).toHaveBeenCalled());
  expect(screen.queryByText(/توکن/)).toBeNull();
  expect(screen.queryByText(/دلار/)).toBeNull();
  emit({ type: "session.usage.updated", usage: { active_seconds: 40, paused_seconds: 20, seconds: 60 } });
  fireEvent.click(screen.getByRole("button", { name: /پایان گفتگو/ }));
  await waitFor(() => expect(api.coachRealtimeEnd).toHaveBeenCalledWith("live-9", { active_seconds: 40, paused_seconds: 20, seconds: 60 }));
  expect(await screen.findByTestId("assistant-ended")).toBeInTheDocument();
  // Typing keeps working after the call, through the same assistant, and voice can be resumed.
  expect(screen.getByRole("button", { name: /گفتگوی صوتی/ })).toBeInTheDocument();
  expect(screen.getByPlaceholderText(/بنویسید یا میکروفون/)).toBeInTheDocument();
});

it("falls back to text when voice can't connect, and shows drafts with a reminder time", async () => {
  vi.spyOn(personalApi, "startLiveInterview").mockResolvedValue(session({ purpose: "assistant" }));
  vi.mocked(api.coachRealtime).mockRejectedValue(Object.assign(new Error("اتصال صوتی برقرار نشد."), { status: 502 }));
  const draft = { draft_id: "d-2", kind: "coach", proposal: { action: "create", title: "تماس با بیمه", okr_level: "task", due_on: "2026-12-01", remind_time: "17:00" }, needs_confirm: true };
  const chat = vi.spyOn(personalApi, "chat").mockResolvedValue({ reply: "پیش‌نویس روی صفحه است.", drafts: [draft], usage: { input_tokens: 1200, output_tokens: 40, cost_microusd: 150 }, session: session({ purpose: "assistant" }) });
  render(<Assistant open onClose={() => {}} />);
  const input = await screen.findByPlaceholderText(/بنویسید یا میکروفون/);
  fireEvent.change(input, { target: { value: "فردا یادم بینداز به بیمه زنگ بزنم" } });
  fireEvent.click(screen.getByRole("button", { name: "ارسال" }));
  await waitFor(() => expect(chat).toHaveBeenCalledWith("iv-1", "فردا یادم بینداز به بیمه زنگ بزنم"));
  expect(await screen.findByTestId("assistant-hold")).toHaveTextContent("۱۷:۰۰");
  expect(screen.queryByRole("button", { name: "گفتگوی متنی" })).toBeNull();
});

it("shows the muted microphone in red", async () => {
  await openLive();
  const mic = screen.getByRole("button", { name: "بی‌صدا کردن میکروفون" });
  fireEvent.click(mic);
  expect(screen.getByRole("button", { name: "روشن کردن میکروفون" }).className).toContain("text-danger");
});

it("gives up on voice and releases the mic when GPT-Live never starts", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    render(<Assistant open onClose={() => {}} />);
    await waitFor(() => expect(api.coachRealtime).toHaveBeenCalled());
    await waitFor(() => expect(track.stop).not.toHaveBeenCalled());
    expect(screen.queryByTestId("assistant-timer")).not.toBeInTheDocument();
    await act(async () => { vi.advanceTimersByTime(16_000); });
    expect(track.stop).toHaveBeenCalled();
    expect(api.coachRealtimeEnd).toHaveBeenCalledWith("live-9", undefined);
    expect(await screen.findByText(/صدای دستیار به این گوشی نرسید/)).toBeInTheDocument();
  } finally { vi.useRealTimers(); }
});

it("keeps a hands-free call running with the screen off, and ends only a forgotten one", async () => {
  await openLive();
  vi.useFakeTimers();
  try {
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
    act(() => { document.dispatchEvent(new Event("visibilitychange")); });
    act(() => { vi.advanceTimersByTime(5 * 60_000); });
    expect(track.stop).not.toHaveBeenCalled();
    expect(api.coachRealtimeEnd).not.toHaveBeenCalled();
    act(() => { vi.advanceTimersByTime(26 * 60_000); });
    expect(track.stop).toHaveBeenCalled();
    expect(api.coachRealtimeEnd).toHaveBeenCalled();
  } finally {
    vi.useRealTimers();
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
  }
});

it("on iOS ends a hidden call soon, keeps the screen awake and says why once", async () => {
  const ua = vi.spyOn(navigator, "userAgent", "get").mockReturnValue("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X)");
  const release = vi.fn(async () => {});
  const request = vi.fn(async () => ({ released: false, release }));
  Object.defineProperty(navigator, "wakeLock", { configurable: true, value: { request } });
  localStorage.removeItem("wg_ios_screen_hint");
  try {
    await openLive();
    expect(await screen.findByText(/صدا فقط با صفحهٔ روشن کار می‌کند/)).toBeInTheDocument();
    await waitFor(() => expect(request).toHaveBeenCalledWith("screen"));
    vi.useFakeTimers();
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
    act(() => { document.dispatchEvent(new Event("visibilitychange")); });
    act(() => { vi.advanceTimersByTime(21_000); });
    expect(track.stop).toHaveBeenCalled();
    expect(release).toHaveBeenCalled();
  } finally {
    vi.useRealTimers();
    ua.mockRestore();
    Reflect.deleteProperty(navigator, "wakeLock");
    localStorage.removeItem("wg_ios_screen_hint");
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
  }
});

it("puts a fresh mic on the call when capture stays muted after a route change", async () => {
  await openLive();
  const first = track;
  const next = fakeTrack("AirPods");
  vi.mocked(navigator.mediaDevices.getUserMedia).mockResolvedValue({ getTracks: () => [next], getAudioTracks: () => [next] } as unknown as MediaStream);
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    first.muted = true;
    act(() => first.fire("mute"));
    await act(async () => { vi.advanceTimersByTime(1_600); });
    await waitFor(() => expect(replaceTrack).toHaveBeenCalledWith(next));
    expect(first.stop).toHaveBeenCalled();
    expect(await screen.findByText("میکروفون: AirPods")).toBeInTheDocument();
    expect(api.coachRealtimeEnd).not.toHaveBeenCalled();
  } finally { vi.useRealTimers(); }
});

it("ignores a short mute that recovers by itself", async () => {
  await openLive();
  vi.useFakeTimers();
  try {
    track.muted = true;
    act(() => track.fire("mute"));
    track.muted = false;
    act(() => track.fire("unmute"));
    act(() => { vi.advanceTimersByTime(2_000); });
    expect(replaceTrack).not.toHaveBeenCalled();
  } finally { vi.useRealTimers(); }
});

it("switches to a connected headset mic when the browser picked the phone's own", async () => {
  const phone = fakeTrack("Phone microphone");
  const headset = fakeTrack("Bluetooth headset");
  const getUserMedia = vi.fn(async (constraints: MediaStreamConstraints) => {
    const picked = (constraints.audio as MediaTrackConstraints).deviceId ? headset : phone;
    return { getTracks: () => [picked], getAudioTracks: () => [picked] } as unknown as MediaStream;
  });
  const enumerateDevices = vi.fn(async () => [
    { kind: "audioinput", deviceId: "default", label: "Default" },
    { kind: "audioinput", deviceId: "bt-1", label: "Bluetooth headset" },
  ]);
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia, enumerateDevices, addEventListener: vi.fn(), removeEventListener: vi.fn() } });
  await openLive();
  expect(getUserMedia).toHaveBeenLastCalledWith({ audio: expect.objectContaining({ deviceId: { exact: "bt-1" } }) });
  expect(phone.stop).toHaveBeenCalled();
  expect(screen.getByText("میکروفون: Bluetooth headset")).toBeInTheDocument();
});

it("stops a microphone that is granted only after the timeout", async () => {
  const { acquireMic } = await import("./Assistant");
  let grant: (stream: MediaStream) => void = () => {};
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: vi.fn(() => new Promise<MediaStream>((resolve) => { grant = resolve; })) } });
  vi.useFakeTimers();
  try {
    const pending = acquireMic(1000);
    const failed = expect(pending).rejects.toThrow("mic_timeout");
    vi.advanceTimersByTime(1001);
    await failed;
    const late = { enabled: true, stop: vi.fn() };
    grant({ getTracks: () => [late] } as unknown as MediaStream);
    await Promise.resolve();
    expect(late.stop).toHaveBeenCalled();
  } finally { vi.useRealTimers(); }
});

const TURN = { urls: ["turn:203.0.113.10:3478?transport=udp"], username: "1:1", credential: "x" };

it("offers our TURN relay, then retries relay-only and remembers it when the first try never starts", async () => {
  localStorage.removeItem("wg_live_relay");
  vi.mocked(api.coachRealtimeIce).mockResolvedValue({ ice_servers: [TURN], ttl: 600 });
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    render(<Assistant open onClose={() => {}} />);
    await waitFor(() => expect(api.coachRealtime).toHaveBeenCalledTimes(1));
    expect(pcConfigs[0]).toEqual({ iceServers: [TURN] });
    await act(async () => { vi.advanceTimersByTime(11_000); });
    await waitFor(() => expect(api.coachRealtime).toHaveBeenCalledTimes(2));
    expect(api.coachRealtimeEnd).toHaveBeenCalledWith("live-9", undefined);
    expect(pcConfigs[1]).toEqual({ iceServers: [TURN], iceTransportPolicy: "relay" });
    expect(screen.queryByText(/صدای دستیار به این گوشی نرسید/)).not.toBeInTheDocument();
    emit({ type: "session.started" });
    await screen.findByTestId("assistant-timer");
    expect(localStorage.getItem("wg_live_relay")).toBe("1");
  } finally { vi.useRealTimers(); localStorage.removeItem("wg_live_relay"); }
});

it("starts relay-only when that worked before, and gives up after the second try", async () => {
  localStorage.setItem("wg_live_relay", "1");
  vi.mocked(api.coachRealtimeIce).mockResolvedValue({ ice_servers: [TURN], ttl: 600 });
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    render(<Assistant open onClose={() => {}} />);
    await waitFor(() => expect(api.coachRealtime).toHaveBeenCalledTimes(1));
    expect(pcConfigs[0]).toEqual({ iceServers: [TURN], iceTransportPolicy: "relay" });
    await act(async () => { vi.advanceTimersByTime(11_000); });
    await waitFor(() => expect(api.coachRealtime).toHaveBeenCalledTimes(2));
    expect(pcConfigs[1]).toEqual({ iceServers: [TURN] });
    expect(localStorage.getItem("wg_live_relay")).toBeNull();
    await act(async () => { vi.advanceTimersByTime(16_000); });
    expect(await screen.findByText(/صدای دستیار به این گوشی نرسید/)).toBeInTheDocument();
    expect(api.coachRealtime).toHaveBeenCalledTimes(2);
  } finally { vi.useRealTimers(); localStorage.removeItem("wg_live_relay"); }
});

it("goes direct as before when the relay endpoint fails", async () => {
  vi.mocked(api.coachRealtimeIce).mockRejectedValue(new Error("offline"));
  render(<Assistant open onClose={() => {}} />);
  await waitFor(() => expect(api.coachRealtime).toHaveBeenCalled());
  expect(pcConfigs[0]).toEqual({ iceServers: [] });
});

it("keeps the mic muted when the call reconnects after the user muted it", async () => {
  await openLive();
  fireEvent.click(screen.getByRole("button", { name: "بی‌صدا کردن میکروفون" }));
  fireEvent.click(screen.getByRole("button", { name: /پایان گفتگو/ }));
  const fresh = fakeTrack();
  vi.mocked(navigator.mediaDevices.getUserMedia).mockResolvedValue({ getTracks: () => [fresh], getAudioTracks: () => [fresh] } as unknown as MediaStream);
  fireEvent.click(await screen.findByRole("button", { name: /گفتگوی صوتی/ }));
  await waitFor(() => expect(api.coachRealtime).toHaveBeenCalledTimes(2));
  expect(fresh.enabled).toBe(false);
});

it("brings back a draft that was left waiting, so it can be confirmed or rejected", async () => {
  vi.mocked(api.coachSession).mockResolvedValue({
    pending_draft: { draft_id: "d-7", kind: "coach", proposal: { action: "create", title: "خرید کتاب", okr_level: "task" } },
  } as unknown as Awaited<ReturnType<typeof api.coachSession>>);
  await openLive();
  expect(await screen.findByText("خرید کتاب")).toBeInTheDocument();
  expect(track.enabled).toBe(false);
});

it("leaves drafts from other screens (tree attach) to their own confirm", async () => {
  vi.mocked(api.coachSession).mockResolvedValue({
    pending_draft: { draft_id: "d-8", kind: "attach", proposal: { action: "batch", ops: [] } },
  } as unknown as Awaited<ReturnType<typeof api.coachSession>>);
  await openLive();
  await waitFor(() => expect(api.coachSession).toHaveBeenCalled());
  expect(screen.queryByRole("button", { name: /تأیید/ })).not.toBeInTheDocument();
});

it("says plainly when the AI service is out of credit instead of a generic connection error", async () => {
  const unavailable = Object.assign(new Error("دستیار هوشمند فعلاً در دسترس نیست و مدیر برنامه باخبر شد."), { status: 503, code: "ai_unavailable" });
  vi.mocked(api.coachRealtime).mockRejectedValue(unavailable);
  render(<Assistant open onClose={() => {}} />);
  expect(await screen.findByText("دستیار هوشمند فعلاً در دسترس نیست و مدیر برنامه باخبر شد.")).toBeInTheDocument();
  expect(screen.queryByText(/روی سرور تنظیم نشده/)).not.toBeInTheDocument();
});

it("opens a past thread after voice, clears the previous conversation and resumes the chosen one", async () => {
  const history = { thread_id: "one", ttl_hours: 24, messages: [{ role: "user" as const, id: "m1", text: "برنامهٔ امروز" }] };
  vi.mocked(personalApi.startLiveInterview).mockResolvedValue(session({ purpose: "assistant", history }));
  vi.spyOn(personalApi, "conversations").mockResolvedValue([{ id: "two", title: "پروژهٔ غرفه", at: "2026-12-16T00:00:00Z" }]);
  const change = vi.spyOn(personalApi, "switchConversation").mockResolvedValue(session({ purpose: "assistant",
    history: { ...history, thread_id: "two", messages: [{ id: "m2", role: "user", text: "نیم ساعت وقت دارم" }] } }));
  await openLive();
  fireEvent.click(screen.getByRole("button", { name: "گفتگوهای اخیر" }));
  fireEvent.click(await screen.findByText("پروژهٔ غرفه"));
  expect(await screen.findByText("نیم ساعت وقت دارم")).toBeInTheDocument();
  expect(change).toHaveBeenCalledWith("iv-1", "one", "two");
  expect(screen.queryByText("برنامهٔ امروز")).not.toBeInTheDocument();
  expect(api.coachRealtimeEnd).toHaveBeenCalled();
});

it("distinguishes a planned day from a deadline with a local reminder", () => {
  const view = describeDraft({ draft_id: "draft", kind: "coach", proposal: {
    action: "patch", item_title: "ناشر", schedule_zone: "Europe/Berlin",
    fields: { planned_on: "2026-12-19", remind_basis: "planned", remind_time: "16:30" },
  } });
  expect(view.chips.map(c => c.text).join(" ")).toMatch(/روز برنامه.*۲۸ آذر.*۱۶:۳۰/);
  expect(view.changes.join(" ")).toContain("Europe/Berlin");
  expect(view.changes.join(" ")).not.toContain("remind_basis");
});

it("allows text and history immediately when a voice call ends during delegation", async () => {
  const history = { thread_id: "one", ttl_hours: 24, messages: [] };
  vi.mocked(personalApi.startLiveInterview).mockResolvedValue(session({ purpose: "assistant", history }));
  await openLive();
  emit({ type: "session.delegation.created" });
  expect(screen.getByText("در حال بررسی…")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /پایان گفتگو/ }));
  expect(screen.queryByText("در حال بررسی…")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "گفتگوهای اخیر" })).toBeEnabled();
  expect(screen.getByPlaceholderText(/بنویسید یا میکروفون/)).toBeEnabled();
});
