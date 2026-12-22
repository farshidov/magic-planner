export type OkrLevel = "objective" | "key_result" | "initiative" | "task";
export type Status = "not_started" | "in_progress" | "done" | "dropped" | "decomposed";
export type EditableStatus = Exclude<Status, "decomposed">;
export type Priority = "critical" | "high" | "medium" | "low";
export type KrStatus = "active" | "achieved_early" | "superseded" | "dropped";
export type Pack = "okr";
export type Recurrence = "none" | "daily" | "weekly";
export type Tab = "today" | "tree" | "calendar";
export type CoachChip = "mine" | "create" | "edit" | "chore";

export interface JalaliDate {
  iso: string | null;
  pretty: string | null;
}

export interface WorkItem {
  revision?: number;
  primary_context_id?: string | null;
  related_context_ids?: string[];
  task_pattern_id?: string | null;
  planned_on?: string | null;
  schedule_start_time?: string | null;
  schedule_duration_minutes?: number | null;
  remind_basis?: 'planned' | 'deadline';
  capacity_warning?: string | null;
  id: string;
  title: string;
  body: string;
  parent_id: string | null;
  /** Server-filled title of the parent, so rows can show it without the full item list. */
  parent_title?: string | null;
  okr_level: OkrLevel | null;
  is_project: boolean;
  status: Status;
  due_on: string | null;
  defer_on: string | null;
  start_on: string | null;
  end_on: string | null;
  remind_time: string | null;
  jalali_due: JalaliDate;
  jalali_defer: JalaliDate;
  jalali_start: JalaliDate;
  jalali_end: JalaliDate;
  theme: string;
  priority: string;
  okr_status: string;
  urgency: number | null;
  importance: number | null;
  estimated_minutes: number | null;
  metric_target: number | null;
  metric_current: number | null;
  metric_unit: string;
  metric_current_changed_at: string | null;
  user_pin_rank: number | null;
  recurrence: Recurrence;
  recurrence_anchor: string | null;
  completion_available_on?: string | null;
  created_at: string;
  updated_at: string;
  today_kind: "update_current" | "action";
  /** A pending snooze: when the reminder comes again (ISO instant). Wins over remind_time on cards. */
  snoozed_until?: string | null;
  score: number;
  children_count: number;
  spawned_id?: string | null;
  recurrence_undo_token?: string;
  spawned_due_on?: string | null;
  /** 0.12 routine lifecycle (server-owned). */
  series_id?: string | null;
  /** When it last became done (ISO instant); null when unknown or not done. */
  completed_at?: string | null;
  recurrence_stop_reason?: string;
  recurrence_stopped_at?: string | null;
  recurrence_stopped_from?: string;
  /** active · paused (something above is closed) · ended (stopped with its initiative). */
  routine_state?: RoutineState | null;
  /** Completing an initiative that ended routines: undo receipt and what it ended. */
  closure_undo_token?: string | null;
  stopped_routines?: string[] | null;
  resumed_routines?: number | null;
}

export type RoutineState = "active" | "paused" | "ended";

export interface DayStats {
  on_time: number;
  late: number;
  open: number;
  missed: number;
  stopped: number;
  unknown: number;
  done: number;
}

export interface TodaySummary { done: number; open: number; overdue: number; total: number }

export type StripState = "done" | "missed" | "pending" | "paused" | "stopped" | "future" | "none" | "late_done" | "unknown";

export interface RoutineStrip {
  series_id: string;
  item_id: string;
  parent_id: string | null;
  title: string;
  cadence: "daily" | "weekly";
  ended: boolean;
  days: { date: string; state: StripState }[];
  on_time: number;
  eligible: number;
}

export interface WeekStats {
  start: string;
  end: string;
  days: { date: string; done: number | null; done_ids: string[] }[];
  total: number;
  routine_on_time: number;
  routine_eligible: number;
  kr_improved: number | null;
}

export interface DecisionJudgment {
  type: "noul" | "choice" | "score";
  noul?: number;
  score?: number;
  choice?: string;
  confidence?: number;
  probabilities?: Record<string, number>;
}
export interface DecisionAttemptEvidence {
  attempt: number;
  llm_model: string;
  jev_model: string;
  elapsed_ms: number;
  mode: string;
  blocker: string;
  judgments: Record<string, DecisionJudgment>;
  questions: Record<string, unknown>;
}
export interface DecisionEvidence {
  run_id: string;
  attempt_count: number;
  mode: "show_draft" | "auto_prefill" | "hold" | "ask_user" | "rewrite";
  shadow: boolean;
  code_blocked?: boolean;
  options: Record<string, string | object>;
  judgments: Record<string, DecisionJudgment>;
  selected_attempt?: number | null;
  selected_candidate_hash?: string;
  latest_attempt?: number | null;
  attempts?: DecisionAttemptEvidence[];
  blocker: string;
  clarification_question: string;
}

export interface DraftProposal {
  draft_id: string;
  proposal: Record<string, unknown>;
  decision?: DecisionEvidence | null;
  expires_at?: string;
  needs_confirm?: boolean;
  kind?: string;
  goal_suggestion?: GoalSuggestionReceipt | null;
}

export interface GoalSuggestionReceipt {
  status: "none" | "pending" | "ready";
  draft_id?: string;
  job_id?: string;
  kind?: "goal_suggestion";
  child_id?: string;
  parent_id?: string;
  confidence?: number;
  reason?: string;
  source?: string;
  expires_at?: string;
  needs_confirm?: boolean;
  decision?: DecisionEvidence | null;
}

export interface CoachDraft {
  draft_id: string;
  kind: string;
  proposal: Record<string, unknown>;
  decision?: DecisionEvidence | null;
  expires_at?: string;
  needs_confirm?: boolean;
}

export interface Reminder {
  kind: string;
  kind_label?: string;
  work_item_id: string | null;
  title: string;
  fire_on: string;
  quiet_suppressed: boolean;
  ready?: boolean;
  remind_time?: string | null;
  server_delivery?: {
    delivery_id: string;
    source_local_date: string;
    event_kind: "explicit_time" | "due_fallback" | "morning_digest" | "night_summary";
    status: "scheduled" | "sending" | "sent" | "skipped" | "failed" | "unknown";
    planned_for: string | null;
  };
}

export const OKR_LABEL: Record<OkrLevel, string> = {
  objective: "هدف",
  key_result: "نتیجه کلیدی",
  initiative: "ابتکار عمل",
  task: "وظیفه",
};

export const STATUS_LABEL: Record<Status, string> = {
  not_started: "شروع نشده",
  in_progress: "در حال انجام",
  done: "انجام شده",
  dropped: "کنار گذاشته شده",
  decomposed: "به کارهای کوچک‌تر شکسته شد",
};

export const PRIORITY_LABEL: Record<Priority, string> = {
  critical: "بحرانی",
  high: "زیاد",
  medium: "متوسط",
  low: "کم",
};

export const KR_STATUS_LABEL: Record<KrStatus, string> = {
  active: "فعال",
  achieved_early: "زودتر تمام شد",
  superseded: "جایگزین شد",
  dropped: "کنار گذاشته شده",
};

export const RECURRENCE_LABEL: Record<Recurrence, string> = {
  none: "هیچ‌وقت",
  daily: "هر روز",
  weekly: "هر هفته",
};

export const STATUS_ORDER: EditableStatus[] = ["not_started", "in_progress", "done", "dropped"];

export function isActiveStatus(s: Status | string): boolean {
  return s === "not_started" || s === "in_progress";
}

// ─── Prototype compatibility aliases ────────────────────────────────────────
// An earlier prototype used different names for some types.
// These aliases let its components import their expected names while
// the real backend contracts (OkrLevel, Status, etc.) remain unchanged.

/** The prototype used `WorkItemLevel`; real type is `OkrLevel`. */
export type WorkItemLevel = OkrLevel;

/** The prototype used `EditableWorkStatus`; real type is `EditableStatus`. */
export type EditableWorkStatus = EditableStatus;

/** The prototype used `WorkStatus`; real type is `Status`. */
export type WorkStatus = Status;

/** The prototype used `RecurrenceRule`; real type is `Recurrence`. */
export type RecurrenceRule = Recurrence;

/** The prototype used `InitiativePriority`; real type is `Priority`. */
export type InitiativePriority = Priority;

/** The prototype used `KeyResultStatus`; real type is `KrStatus`. */
export type KeyResultStatus = KrStatus;

/**
 * Integer importance/urgency as stored by the real backend.
 * 1 = کم (low), 2 = متوسط (medium), 3 = زیاد (high).
 */
export type ImportanceUrgency = 1 | 2 | 3;

const _URGENCY_LABEL: Record<ImportanceUrgency, string> = {
  1: "کم",
  2: "متوسط",
  3: "زیاد",
};

/** Human-readable label for a backend urgency integer. */
export function urgencyToLabel(v: 1 | 2 | 3): string {
  return _URGENCY_LABEL[v];
}

/** Human-readable label for a backend importance integer. */
export function importanceToLabel(v: 1 | 2 | 3): string {
  return _URGENCY_LABEL[v]; // same scale
}

/** Inbox-style captures: no cream sheet. Coach / structure still confirms. */
export function isSimpleCapture(p: Record<string, unknown>): boolean {
  const level = p.okr_level;
  const action = p.action;
  if (action === "memory" || action === "set_current" || action === "patch") return false;
  if (level && level !== "task") return false;
  if (p.parent_id || p.is_project || p.metric_current != null || p.metric_target != null) return false;
  for (const field of ["defer_on", "start_on", "end_on", "metric_unit", "estimated_minutes", "user_pin_rank"]) {
    if (p[field] != null && p[field] !== "") return false;
  }
  if (p.status && p.status !== "not_started" && p.status !== "in_progress") return false;
  if (p.recurrence && p.recurrence !== "none") return false;
  if (p.priority || p.theme) return false;
  if (typeof p.body === "string" && p.body.trim()) return false;
  return (p.importance == null || p.importance === 1) && (p.urgency == null || p.urgency === 1);
}

export interface UndoRecord {
  id: string;
  label: string;
  item_id: string;
  previous_status: Status;
  spawned_next_id?: string | null;
  /** Extra line, e.g. that the next copy of a repeating task was created. */
  detail?: string | null;
}
