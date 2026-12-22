import { request } from "./api";

export type ContextKind = "role" | "area" | "project";
export type ContextScope = "managed" | "busy_only";
export type PlanningMode = "daily" | "goal_driven" | "mixed";

export interface PersonalContext {
  id: string;
  kind: ContextKind;
  label: string;
  aliases: string[];
  definition: string;
  included_examples: string[];
  excluded_examples: string[];
  parent_context_id: string | null;
  planning_mode: PlanningMode;
  scope_mode: ContextScope;
  weekly_capacity_minutes: number | null;
  status: "active" | "archived" | "merged";
  merged_into_id: string | null;
  revision: number;
}

export interface TaskPattern {
  id: string;
  context_id: string | null;
  title: string;
  definition: string;
  positive_examples: string[];
  negative_examples: string[];
  defaults: Record<string, unknown>;
  status: "proposed" | "confirmed" | "archived";
  revision: number;
}

export interface ContextFact {
  id: string;
  subject_id: string;
  field_key: string;
  typed_value: unknown;
  source_kind: string;
  source_ref: string | null;
  status: "proposed" | "confirmed" | "superseded";
  confirmed_at: string | null;
  valid_from: string | null;
  valid_until: string | null;
  revision: number;
}

export interface PersonalContextSnapshot {
  revision: number;
  policy_version: string | null;
  last_reviewed_at: string | null;
  contexts: PersonalContext[];
  patterns: TaskPattern[];
  facts: ContextFact[];
  interview_due: boolean;
  interview_done?: boolean;
  exception_interview_due: boolean;
  features: { interview: boolean; autofill: boolean };
}

export interface ChoiceOption { key: string; label: string; }
export interface InterviewQuestion {
  question_id: string;
  module: string;
  text: string;
  answer_mode: "free_text" | "single_choice_with_free_text" | "multi_choice_with_free_text";
  options: ChoiceOption[];
  allow_skip: boolean;
  target_fields?: string[];
}
export interface InterviewCard {
  id: string;
  type: "context" | "pattern" | "fact" | "preference" | "conflict";
  title: string;
  summary: string;
  status: "proposed" | "confirmed" | "conflict";
  source_ref?: string | null;
  fields: Record<string, unknown>;
  editable_fields?: string[];
}
export interface InterviewSession {
  history?: ConversationHistory;
  id: string;
  trigger: "setup" | "monthly" | "exception" | "user_requested";
  state: "source_selection" | "opening" | "module_selection" | "interviewing" | "summary_review" | "confirmed" | "paused" | "cancelled" | "expired";
  selected_source_ids: string[];
  source_selection_revision: number;
  available_sources: Array<{ id: string; label: string; enabled: boolean }>;
  selected_modules: string[];
  modules_proposed: string[];
  module_catalog: Array<{ id: string; label: string; description: string }>;
  question_count: number;
  question_limit: number;
  active_elapsed_seconds: number;
  time_limit_seconds: number;
  current_question: InterviewQuestion | null;
  summary: { cards: Array<{ card_id: string; kind: string; subject_id: string | null; field_key: string; title: string; value: unknown; source_refs: string[]; source_kind: string }>; unresolved_questions: string[] } | null;
  profile_revision: number;
  revision: number;
  job?: { id: string; status: string; error_code: string | null } | null;
  /** "live" = voice-first GPT-Live interview with Responses delegation; "text" = legacy step flow. */
  mode?: "live" | "text";
  covered?: string[];
  noted?: InterviewNote[];
  use_existing_data?: boolean;
  purpose?: "onboarding" | "assistant";
}
export interface InterviewNote { card_id: string; title: string; kind: string; category: string; }
export interface InterviewSessionResponse extends InterviewSession {}
export interface InterviewStartResponse { session: InterviewSession; }

export interface AutomationQuestion {
  id: string;
  work_item_id: string;
  text: string;
  options: ChoiceOption[];
  reason: string;
  revision: number;
  created_at: string;
}
export interface AutomationBatchSummary {
  id: string;
  status: string;
  summary: string;
  created_at: string;
  applied_at: string | null;
  can_undo: boolean;
  revision: number;
}
export interface AutomationBatchDetail extends AutomationBatchSummary {
  operations: Array<{ label: string; before: unknown; after: unknown; reason: string }>;
}

export interface CoachDraftLike { draft_id: string; kind: string; proposal: Record<string, unknown>; expires_at?: string; needs_confirm?: boolean }
export type AssistantMode = "auto" | "assistant" | "interview";
export type Conversation = { id: string; title: string; at: string };
export type ConversationMessage = { role: "user" | "assistant"; text: string };
export type ConversationHistory = {
  thread_id: string;
  ttl_hours: number;
  messages: (ConversationMessage & { id: string })[];
};
export interface AssistantUsageTotals { input_tokens: number; output_tokens: number; cost_microusd: number; responses: number }

export const personalApi = {
  profile: () => request<PersonalContextSnapshot>("/api/personal-context/"),
  patchContext: (profileRevision: number, id: string, expectedContextRevision: number, fields: Partial<PersonalContext>) =>
    request<{ context: PersonalContext; revision: number }>(`/api/personal-context/${encodeURIComponent(id)}/`, { method: "PATCH", body: JSON.stringify({ expected_revision: profileRevision, expected_context_revision: expectedContextRevision, context: fields }) }),
  interviewSources: () => request<{ sources: InterviewSession["available_sources"] }>("/api/interviews/sources/"),
  currentInterview: async () => {
    const result = await request<{ session: InterviewSession | null }>("/api/interviews/");
    return result.session;
  },
  createInterview: async (body: { trigger: InterviewSession["trigger"] }) => {
    const result = await request<{ session: InterviewSession }>("/api/interviews/", { method: "POST", body: JSON.stringify(body) });
    return result;
  },
  selectSources: (id: string, source_ids: string[], expected_revision: number) =>
    request<{ session: InterviewSession }>(`/api/interviews/${encodeURIComponent(id)}/sources/`, { method: "POST", body: JSON.stringify({ source_ids, expected_revision }) }).then((result) => result.session),
  selectModules: (id: string, module_ids: string[], expected_revision: number) =>
    request<{ session: InterviewSession }>(`/api/interviews/${encodeURIComponent(id)}/modules/`, { method: "POST", body: JSON.stringify({ module_ids, expected_revision }) }).then((result) => result.session),
  interview: async (id: string) => (await request<{ session: InterviewSession }>(`/api/interviews/${encodeURIComponent(id)}/`)).session,
  answer: (id: string, body: { question_id: string; answer_text?: string; selected_options: string[]; client_event_id: string }) =>
    request<{ turn_id: string; job_id: string; status: string; session_revision: number }>(`/api/interviews/${encodeURIComponent(id)}/answers/`, { method: "POST", body: JSON.stringify(body) }),
  confirmInterview: (id: string, body: { expected_revision: number; edits: Record<string, { value: unknown; accepted: boolean }> }) =>
    request<{ session: InterviewSession }>(`/api/interviews/${encodeURIComponent(id)}/summary/confirm/`, { method: "POST", body: JSON.stringify(body) }).then((result) => result.session),
  pauseInterview: (id: string, expected_revision: number) => request<{ session: InterviewSession }>(`/api/interviews/${encodeURIComponent(id)}/pause/`, { method: "POST", body: JSON.stringify({ expected_revision }) }).then((result) => result.session),
  resumeInterview: (id: string, expected_revision: number) => request<{ session: InterviewSession }>(`/api/interviews/${encodeURIComponent(id)}/resume/`, { method: "POST", body: JSON.stringify({ expected_revision }) }).then((result) => result.session),
  cancelInterview: (id: string, expected_revision: number) => request<{ session: InterviewSession }>(`/api/interviews/${encodeURIComponent(id)}/cancel/`, { method: "POST", body: JSON.stringify({ expected_revision }) }).then((result) => result.session),
  startLiveInterview: (trigger: InterviewSession["trigger"] = "user_requested", mode: AssistantMode = "auto") =>
    request<{ session: InterviewSession }>("/api/interviews/live/", { method: "POST", body: JSON.stringify({ trigger, mode }) }).then((result) => result.session),
  conversations: (id: string) =>
    request<{ threads: Conversation[] }>(`/api/interviews/${encodeURIComponent(id)}/conversations/`).then((result) => result.threads),
  switchConversation: (id: string, expected: string, target: string | null) =>
    request<{ session: InterviewSession }>(`/api/interviews/${encodeURIComponent(id)}/conversations/`, {
      method: "POST", body: JSON.stringify({ expected, target }),
    }).then((result) => result.session),
  saveTranscript: (id: string, live_session_id: string, thread_id: string, messages: (ConversationMessage & { event_id: string })[]) =>
    request<{ ok: boolean }>(`/api/interviews/${encodeURIComponent(id)}/transcript/`, {
      method: "POST", body: JSON.stringify({ live_session_id, thread_id, messages }),
    }),
  chat: (id: string, text: string, thread_id?: string) =>
    request<{ reply: string; drafts: CoachDraftLike[]; usage: { input_tokens: number; output_tokens: number; cost_microusd: number }; session: InterviewSession }>(
      `/api/interviews/${encodeURIComponent(id)}/chat/`, { method: "POST", body: JSON.stringify({ text, thread_id }) }),
  reviewInterview: (id: string) =>
    request<{ session: InterviewSession }>(`/api/interviews/${encodeURIComponent(id)}/review/`, { method: "POST", body: "{}" }).then((result) => result.session),
  relayUsage: (id: string, body: { live_session_id: string; response_id: string; model?: string; usage: unknown }) =>
    request<{ totals: AssistantUsageTotals }>(`/api/interviews/${encodeURIComponent(id)}/usage/`, { method: "POST", body: JSON.stringify(body) }),
  interviewTool: (id: string, body: { live_session_id: string; call_id: string; name: string; arguments: unknown }) =>
    request<{ output: unknown; session: InterviewSession }>(`/api/interviews/${encodeURIComponent(id)}/tool/`, { method: "POST", body: JSON.stringify(body) }),
  setInterviewConsent: (id: string, use_existing_data: boolean) =>
    request<{ session: InterviewSession }>(`/api/interviews/${encodeURIComponent(id)}/consent/`, { method: "POST", body: JSON.stringify({ use_existing_data }) }).then((result) => result.session),
  forgetInterviewNote: (id: string, card_id: string) =>
    request<{ session: InterviewSession }>(`/api/interviews/${encodeURIComponent(id)}/forget/`, { method: "POST", body: JSON.stringify({ card_id }) }).then((result) => result.session),
  continueInterview: (id: string) =>
    request<{ session: InterviewSession }>(`/api/interviews/${encodeURIComponent(id)}/continue/`, { method: "POST", body: "{}" }).then((result) => result.session),
  questions: () => request<{ results: AutomationQuestion[] }>("/api/automation/questions/"),
  answerAutomation: (id: string, answer: string, revision: number) => request<{ ok: boolean }>(`/api/automation/questions/${encodeURIComponent(id)}/answer/`, { method: "POST", body: JSON.stringify({ answer, revision }) }),
  rejectAutomation: (id: string, revision: number) => request<{ ok: boolean }>(`/api/automation/questions/${encodeURIComponent(id)}/reject/`, { method: "POST", body: JSON.stringify({ revision }) }),
  batches: () => request<{ results: AutomationBatchSummary[] }>("/api/automation/batches/"),
  batch: (id: string) => request<AutomationBatchDetail>(`/api/automation/batches/${encodeURIComponent(id)}/`),
  undoBatch: (id: string, revision: number) => request<{ id: string; status: string }>(`/api/automation/batches/${encodeURIComponent(id)}/undo/`, { method: "POST", body: JSON.stringify({ revision }) }),
};
