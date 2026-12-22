import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { accountTimeZone, setAccountTimeZone } from "./timezone";
import { clearPendingOpen, digestFromSearch, localIsoDate, safeAppTarget, shouldRefreshOnResume, takePendingOpen, type DigestKind } from "./pushOpen";
import { DigestSheet } from "./components/DigestSheet";
import { readPendingAttention, savePendingAttention, setAttentionHold } from "./attentionHold";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Bell, BellOff, Calendar, CheckCircle2, X, ListTree, LogOut, Sparkles } from "lucide-react";
import { APP_NAME, Logo, LogoMark } from "./brand";
import { api, AuthError, SESSION_GENERATION_KEY, type PushTestResult, assertSessionCurrent, endLocalSession, getOfflineAccountId, getToken, restoreSession, sessionGeneration, type MeUser, type ExecutionMutationResponse, type PrimaryFocusSnapshot, type PushSubscriptionStatus } from "./api";
import {
  accessTokenAccountId,
  clearLegacyCaptures,
  discardOfflineOperation,
  offlineWorkspaceId,
  queueOfflineOperation,
  readCachedToday,
  readLegacyCaptures,
  readOfflineOperations,
  saveCachedToday,
  saveOfflineIdentity,
  updateOfflineOperation,
  withOfflineReplayLock,
  type OfflineOperation,
} from "./offlineQueue";
import type { DecisionEvidence, GoalSuggestionReceipt, OkrLevel, Status, Tab, WorkItem } from "./types";
import { OKR_LABEL, PRIORITY_LABEL, isSimpleCapture } from "./types";
import { shouldNotifyLocally } from "./reminderProjection";
import { addDaysIso, prettyIso } from "./jalali";
import { nextOccurrenceCopy } from "./copy";
import { cn } from "./lib/utils";
import { clearNotifications, notificationStatus, notifyUser, pingTestNotification, pushDeviceId, pushSupported, requestNotifications, setPushOptedOut, subscribeForWebPush, unsubscribeWebPush, type NotifStatus } from "./permissions";
import { syncPushSubscription } from "./pushSync";
import { Login } from "./components/Login";
import { TodayView } from "./components/TodayView";
import { CaptureBar } from "./components/CaptureBar";
import { CreamConfirm } from "./components/CreamConfirm";
import { requiresDecisionReview } from "./components/DecisionEvidence";
import { ItemSheet } from "./components/ItemSheet";
import { InstallBanner } from "./components/InstallBanner";
import { UpdateNotice } from "./components/UpdateNotice";
import { ContextSheet } from "./components/ContextSheet";
import { ToastUndo } from "./components/ToastUndo";
import { ThemeToggle } from "./components/ThemeToggle";
import { BootSkeleton, TodaySkeleton } from "./components/BootSkeleton";
import { canAttach, wouldCycle } from "./hierarchyRules";
import { personalApi } from "./personal";

// Screens that open later load on demand, so the first paint ships less JavaScript.
const ArchiveSheet = lazy(() => import("./components/ArchiveSheet").then((module) => ({ default: module.ArchiveSheet })));
const TreeView = lazy(() => import("./components/TreeView").then((module) => ({ default: module.TreeView })));
const CalendarView = lazy(() => import("./components/CalendarView").then((module) => ({ default: module.CalendarView })));
const AccountSettings = lazy(() => import("./components/AccountSettings").then((module) => ({ default: module.AccountSettings })));
const ReminderQuickCard = lazy(() => import("./components/ReminderQuickCard").then((module) => ({ default: module.ReminderQuickCard })));
const AdminUsage = lazy(() => import("./components/AdminUsage").then((module) => ({ default: module.AdminUsage })));
const TodayPlanning = lazy(() => import("./components/TodayPlanning").then((module) => ({ default: module.TodayPlanning })));
const WeeklyReviewSheet = lazy(() => import("./components/WeeklyReviewSheet").then((module) => ({ default: module.WeeklyReviewSheet })));
const PersonalContextPanel = lazy(() => import("./components/PersonalContextPanel").then((module) => ({ default: module.PersonalContextPanel })));
const Assistant = lazy(() => import("./components/Assistant").then((module) => ({ default: module.Assistant })));
const NotificationPermissionHelp = lazy(() => import("./components/NotificationPermissionHelp").then((module) => ({ default: module.NotificationPermissionHelp })));


function planningTaskAsWorkItem(task: import("./api").PlanningTask): WorkItem {
  const jalaliDue = task.due_on ? { iso: task.due_on, pretty: prettyIso(task.due_on) } : { iso: null, pretty: null };
  const blankDate = { iso: null, pretty: null };
  return {
    id: task.id, title: task.title, body: "", parent_id: null, okr_level: task.okr_level, is_project: false,
    status: task.status, due_on: task.due_on, defer_on: null, start_on: null, end_on: null, remind_time: null,
    jalali_due: jalaliDue, jalali_defer: blankDate, jalali_start: blankDate, jalali_end: blankDate,
    theme: "", priority: "", okr_status: "active", urgency: task.urgency, importance: task.importance,
    estimated_minutes: null, metric_target: null, metric_current: null, metric_unit: "", metric_current_changed_at: null,
    user_pin_rank: task.user_pin_rank, recurrence: "none", recurrence_anchor: null,
    created_at: task.updated_at, updated_at: task.updated_at, today_kind: "action", score: 0, children_count: 0,
  };
}

const PUSH_RESYNC_MS = 5 * 60_000;

/** Queries that depend on work items. */
const GRAPH_QUERY_KEYS = [
  ["today"], ["items"], ["planning-today"], ["reminders"], ["commitments"], ["planning-commitments"],
  ["weekly-review"], ["automation-batches"], ["automation-questions"], ["trash"], ["stats"],
] as const;
/** What a single item edit can change besides the item itself (membership, ranking, reminders). */
const TODAY_QUERY_KEYS = [["today"], ["planning-today"], ["reminders"], ["stats"]] as const;

interface DraftUI {
  offlineOperationId?: string;
  remindTime?: string | null;
  id: string;
  kind: "capture" | "coach" | "prioritize" | "attach";
  proposal: Record<string, unknown>;
  decision?: DecisionEvidence | null;
}

function captureSubmission(payload: Record<string, unknown>, key: string) {
  return {
    title: String(payload.title || ""),
    due_on: typeof payload.due_on === "string" ? payload.due_on : undefined,
    planned_on: typeof payload.planned_on === "string" ? payload.planned_on : undefined,
    remind_time: typeof payload.remind_time === "string" ? payload.remind_time : undefined,
    idempotency_key: key,
  };
}

function captureAccepted(proposal: Record<string, unknown>, payload: Record<string, unknown>) {
  const accepted: Record<string, unknown> = {
    ...proposal, okr_level: proposal.okr_level || "task", status: proposal.status || "in_progress",
  };
  if (!Object.prototype.hasOwnProperty.call(accepted, "due_on")) {
    accepted.due_on = payload.personal_dates ? null : (payload.due_on || payload.fallback_due_on || null);
  }
  if (!accepted.planned_on && payload.planned_on) accepted.planned_on = payload.planned_on;
  if (payload.remind_time) accepted.remind_time = payload.remind_time;
  return accepted;
}

function clearReminderHash() {
  if (window.location.hash.startsWith("#remind=")) {
    window.history.replaceState({}, "", window.location.pathname + window.location.search);
  }
}

export default function App() {
  const qc = useQueryClient();
  const [sessionReady, setSessionReady] = useState(false);
  const [sessionAttempt, setSessionAttempt] = useState(0);
  const [authed, setAuthed] = useState(false);
  const [tab, setTab] = useState<Tab>("today");
  const [hierarchyOpen, setHierarchyOpen] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);
  const [calendarVisited, setCalendarVisited] = useState(false);
  const [attachChild, setAttachChild] = useState<WorkItem | null>(null);
  const [chosenParent, setChosenParent] = useState<WorkItem | null>(null);
  const hierarchyOrigin = useRef<WorkItem | null>(null);
  const hierarchyFocus = useRef<HTMLElement | null>(null);
  const [draft, setDraft] = useState<DraftUI | null>(null);
  const [openItem, setOpenItem] = useState<WorkItem | null>(null);
  const [archiveOpen, setArchiveOpen] = useState(false);
  const [offline, setOffline] = useState(!navigator.onLine);
  const [replayWake, setReplayWake] = useState(0);
  const replayFailures = useRef(0);
  const accountId = accessTokenAccountId(getToken()) || (offline ? getOfflineAccountId() : null);
  const [offlineOperations, setOfflineOperations] = useState<OfflineOperation[]>([]);
  const [legacyCaptures, setLegacyCaptures] = useState(() => readLegacyCaptures());
  const [pushDenied, setPushDenied] = useState(false);
  const [hidePushPrompt, setHidePushPrompt] = useState(() => {
    try { return sessionStorage.getItem("wg.hidePushPrompt") === "1"; } catch { return false; }
  });
  const [pushAsk, setPushAsk] = useState(false);
  const [permissionHelpOpen, setPermissionHelpOpen] = useState(false);
  // The latest askNotifications, for listeners registered once.
  const askNotificationsRef = useRef<(mode?: "ask" | "test") => Promise<NotifStatus>>(async () => notificationStatus());
  const [errorBanner, setErrorBanner] = useState("");
  const [bannerErr, setBannerErr] = useState(false);
  const authLink = new URLSearchParams(window.location.search).get("auth");
  const authPage = authLink === "reset" || authLink === "verify" || authLink === "magic";
  const [settingsOpen, setSettingsOpen] = useState(() => new URLSearchParams(window.location.search).has("calendar") || authLink === "change-email");
  const [logoutConfirm, setLogoutConfirm] = useState(false);
  const [coachOpen, setCoachOpen] = useState(false);
  const [assistantPrompt, setAssistantPrompt] = useState("");
  const [assistantMode, setAssistantMode] = useState<"auto" | "assistant" | "interview">("auto");
  const [captureFocus, setCaptureFocus] = useState(0);
  const [deletedToast, setDeletedToast] = useState<{ batchId: string; label: string } | null>(null);
  // Action token of the reminder the quick card is showing (notification tap or a push while open).
  // A card that was open when the page reloaded (an update, a crash) comes back.
  const [restoredAttention] = useState(() => readPendingAttention());
  const [reminderToken, setReminderToken] = useState<string | null>(restoredAttention?.reminderToken ?? null);
  // The reminder's item, when the tap carried it: the way out if the token no longer works.
  const [reminderItemId, setReminderItemId] = useState<string | null>(restoredAttention?.reminderItemId ?? null);
  const [interviewCardHidden, setInterviewCardHidden] = useState(() => localStorage.getItem("wg_interview_later") === "1");
  useEffect(() => {
    if (!deletedToast) return;
    const timer = window.setTimeout(() => setDeletedToast((current) => (current?.batchId === deletedToast.batchId ? null : current)), 6000);
    return () => window.clearTimeout(timer);
  }, [deletedToast]);
  const [adminOpen, setAdminOpen] = useState(false);
  const [weeklyReviewOpen, setWeeklyReviewOpen] = useState(false);
  const [personalContextOpen, setPersonalContextOpen] = useState(false);
  const [quiet, setQuiet] = useState({ start: "22:00", end: "08:00" });
  const [morning, setMorning] = useState({ start: "07:30", end: "09:00" });
  const [pushStatus, setPushStatus] = useState<PushSubscriptionStatus | null>(null);
  const [pushDevice] = useState(() => pushDeviceId());
  const [lastTestResult, setLastTestResult] = useState<PushTestResult | null>(() => {
    try {
      const value = localStorage.getItem(`wg_push_test_result:${pushDeviceId()}`);
      return value === "shown" || value === "failed" || value === "server" || value === "server_failed" ? value : null;
    } catch {
      return null;
    }
  });
  const [pendingDue, setPendingDue] = useState<string | null>(null);
  const [pendingDueLabel, setPendingDueLabel] = useState<string | null>(null);
  const [pendingRemindTime, setPendingRemindTime] = useState<string | null>(null);
  const [goalSuggestion, setGoalSuggestion] = useState<{ receipt: GoalSuggestionReceipt; item: WorkItem } | null>(null);
  const [goalSuggestionConfirm, setGoalSuggestionConfirm] = useState(false);
  const [highlightId, setHighlightId] = useState<string | null>(null);
  const [undoState, setUndoState] = useState<{
    id: string;
    title: string;
    previousStatus: Status;
    spawnedId?: string | null;
    spawnedDueOn?: string | null;
    recurrenceUndoToken?: string;
    checkInId?: string;
    expectedUpdatedAt?: string;
    /** Completing an initiative ended its routines: one undo restores all of it. */
    closureUndoToken?: string | null;
    stoppedCount?: number;
    finishedRoutine?: boolean;
  } | null>(null);
  const [attachBusy, setAttachBusy] = useState(false);
  const attachIdempotencyRef = useRef(new Map<string, string>());
  const liveCoachRef = useRef(false);
  const undoTimerRef = useRef<number | null>(null);
  const handledPushLinkRef = useRef(false);
  const handledItemLinkRef = useRef(false);
  // Morning/night summary sheet opened from its notification.
  const [digest, setDigest] = useState<DigestKind | null>(restoredAttention?.digest ?? null);
  // Bumped when a notification tap lands in an app that is already running, so the link
  // effects below read the new URL (they otherwise run once per session).
  const [pushLinkTick, setPushLinkTick] = useState(0);
  // Where this page started: a cold start from a tap already carries the tap in its URL.
  const startLocationRef = useRef(window.location.pathname + window.location.search + window.location.hash);
  const lastWorkRefreshRef = useRef(Date.now());

  // While a reminder card or summary sheet is open, an update waits (no reload, no
  // "what's new" dialog on top), and the card survives a reload that happens anyway.
  useEffect(() => {
    const open = Boolean(reminderToken || digest);
    setAttentionHold("push-card", open);
    savePendingAttention(open ? { reminderToken, reminderItemId, digest } : null);
  }, [reminderToken, reminderItemId, digest]);
  useEffect(() => () => setAttentionHold("push-card", false), []);

  // Automatic sign-outs (expired session, auth error) keep this device's push subscription:
  // dropping it here silently ended reminders. An explicit logout revokes it first
  // (disablePushBeforeLogout).
  const signOut = useCallback(() => {
    clearReminderHash();
    void clearNotifications();
    setReminderToken(null);
    setDigest(null);
    setLogoutConfirm(false);
    setPushStatus(null);
    setUndoState(null);
    setDeletedToast(null);
    setErrorBanner("");
    setAssistantPrompt("");
    try { endLocalSession(); } catch { /* a sibling tab has already replaced the session */ }
    setAuthed(false);
    qc.clear();
    setDraft(null);
    setOpenItem(null);
    setHierarchyOpen(false);
    setHelpOpen(false);
    setAttachChild(null);
    setChosenParent(null);
    setCalendarVisited(false);
    setTab("today");
    setPendingDue(null);
    setPendingDueLabel(null);
    setPendingRemindTime(null);
    setGoalSuggestion(null);
    setGoalSuggestionConfirm(false);
    attachIdempotencyRef.current.clear();
    setArchiveOpen(false);
    setSettingsOpen(false);
    setCoachOpen(false);
    setAdminOpen(false);
    setWeeklyReviewOpen(false);
    setPersonalContextOpen(false);
    setOfflineOperations([]);
  }, [qc]);

  // Work changed: reload work data only. Account, flags and profile have their own
  // refresh paths, so they are not refetched after every edit.
  const refresh = useCallback(async () => {
    await Promise.all(GRAPH_QUERY_KEYS.map((queryKey) => qc.invalidateQueries({ queryKey })));
  }, [qc]);
  const refreshToday = useCallback(async () => {
    await Promise.all(TODAY_QUERY_KEYS.map((queryKey) => qc.invalidateQueries({ queryKey })));
  }, [qc]);

  const closeReminderCard = useCallback(() => { setReminderToken(null); setReminderItemId(null); }, []);

  const syncOfflineQueueState = useCallback(() => {
    if (accountId) setOfflineOperations(readOfflineOperations(accountId));
  }, [accountId]);

  const enabled = sessionReady && authed && !authPage;
  // A snapshot taken once per account: it seeds the first paint, it is not live state.
  const cachedToday = useMemo(() => readCachedToday(accountId), [accountId]);
  const meQ = useQuery({ queryKey: ["me", accountId], queryFn: api.me, enabled: enabled && !offline, retry: false });
  const wsQ = useQuery({ queryKey: ["workspace", accountId], queryFn: api.workspace, enabled: enabled && !offline, retry: false });
  const todayQ = useQuery({
    queryKey: ["today", accountId], queryFn: () => api.today(null), enabled: enabled && !offline, retry: false,
    initialData: cachedToday?.today,
    initialDataUpdatedAt: cachedToday ? Date.parse(cachedToday.saved_at) : undefined,
  });
  // The full item list (tree, calendar, sheets) waits until Today's own request settles,
  // so the first screen doesn't share a slow link with the biggest response.
  const [itemsUnlocked, setItemsUnlocked] = useState(() => new URLSearchParams(window.location.search).has("item"));
  useEffect(() => {
    if (!itemsUnlocked && (todayQ.isFetched || todayQ.isError || tab !== "today" || hierarchyOpen)) setItemsUnlocked(true);
  }, [itemsUnlocked, todayQ.isFetched, todayQ.isError, tab, hierarchyOpen]);
  const itemsQ = useQuery({ queryKey: ["items", accountId], queryFn: () => api.items(null), enabled: enabled && !offline && itemsUnlocked, retry: false });
  const featuresQ = useQuery({ queryKey: ["features", accountId], queryFn: api.features, enabled: enabled && !offline, staleTime: 30_000, retry: false });
  const personalContextQ = useQuery({ queryKey: ["personal-context"], queryFn: personalApi.profile, enabled: enabled && !offline, staleTime: 30_000, retry: false });
  const personalInterviewAvailable = personalContextQ.data?.features?.interview === true;
  const personalDatesEnabled = personalContextQ.data?.policy_version === "personal_automation_v1";
  const remindersQ = useQuery({
    queryKey: ["reminders", accountId], queryFn: () => api.reminders(pushDevice),
    enabled: enabled && !offline && !coachOpen, retry: false, staleTime: 30_000, refetchInterval: 120_000,
  });
  const reminders = remindersQ.data?.reminders ?? [];
  const me = meQ.data ?? null;
  // Instants (sessions, syncs) print in the account zone, like the server's today and reminders.
  setAccountTimeZone(me?.timezone);
  const items = itemsQ.data ?? [];
  const todayItems = todayQ.data?.items ?? [];
  const emptyCopy = todayQ.data?.empty_copy || "هنوز کاری برای امروز نیست.";
  const failedReads = [todayQ, itemsQ, meQ, wsQ].filter((query) => query.isError && !(query.error instanceof AuthError));
  const jalaliToday = todayQ.data?.jalali_today || "";
  const gregorianToday = todayQ.data?.today || "";
  const todaySummary = todayQ.data?.summary ?? null;
  const [calendarMode, setCalendarMode] = useState<"due" | "done">("due");
  // Routine strips and week figures: one server count, loaded only where shown.
  const statsQ = useQuery({
    queryKey: ["stats", accountId], queryFn: api.stats,
    enabled: enabled && !offline && (tab === "tree" || weeklyReviewOpen), staleTime: 30_000, retry: false,
  });
  // Until flags arrive, keep the layout the user saw last time instead of switching it mid-view.
  const planningMode = featuresQ.isSuccess
    ? (featuresQ.data?.features?.weekly_planning ?? false)
    : (cachedToday?.weekly_planning ?? false);
  const planningTodayQ = useQuery({
    queryKey: ["planning-today", gregorianToday],
    queryFn: () => api.planningToday(gregorianToday),
    enabled: enabled && !offline && planningMode && Boolean(gregorianToday),
    staleTime: 30_000,
    retry: false,
    initialData: cachedToday?.planning_today,
    initialDataUpdatedAt: cachedToday ? Date.parse(cachedToday.saved_at) : undefined,
  });
  const itemsRef = useRef(items);
  const openRef = useRef(openItem);
  itemsRef.current = items;
  openRef.current = openItem;

  // The open sheet holds a copy of its item. When fresh data lands (a snooze from a
  // reminder, an edit on another device), take the newer copy; with the same revision take
  // only server-owned fields, so an edit still in flight is not overwritten.
  useEffect(() => {
    const current = openRef.current;
    if (!current) return;
    const fresh = items.find((row) => row.id === current.id) || todayItems.find((row) => row.id === current.id);
    if (!fresh) return;
    if (fresh.updated_at > current.updated_at) {
      setOpenItem((value) => (value?.id === fresh.id ? { ...value, ...fresh } : value));
    } else if (fresh.updated_at === current.updated_at && (fresh.snoozed_until ?? null) !== (current.snoozed_until ?? null)) {
      setOpenItem((value) => (value?.id === fresh.id ? { ...value, snoozed_until: fresh.snoozed_until ?? null } : value));
    }
  }, [items, todayItems]);

  const offlineWorkspace = me?.workspace_id || offlineWorkspaceId(accountId);
  const queueOperation = useCallback((operation: Omit<OfflineOperation, "schema_version" | "operation_id" | "workspace_id" | "client_at" | "status"> & { operation_id?: string }) => {
    if (!accountId || !offlineWorkspace) {
      flash(undefined, "برای نگهداری امن کار آفلاین، ابتدا یک‌بار آنلاین وارد حساب شوید.", true);
      return null;
    }
    try {
      const row = queueOfflineOperation(accountId, offlineWorkspace, operation);
      syncOfflineQueueState();
      return row;
    } catch {
      flash(undefined, "ذخیرهٔ محلی ممکن نشد؛ فضای دستگاه را بررسی کنید.", true);
      return null;
    }
  }, [accountId, offlineWorkspace, syncOfflineQueueState]);

  const cachePrimaryFocus = useCallback((snapshot: PrimaryFocusSnapshot) => {
    if (accountId && !offline && todayQ.data) saveCachedToday(accountId, todayQ.data, {
      weekly_planning: planningMode,
      today_primary_focus: featuresQ.data?.features?.today_primary_focus ?? cachedToday?.today_primary_focus,
      planning_today: planningTodayQ.data,
      primary_focus: snapshot,
      objectives: itemsQ.data?.filter((item) => item.okr_level === "objective"),
    });
  }, [accountId, offline, todayQ.data, planningMode, featuresQ.data, planningTodayQ.data, itemsQ.data]);

  const updateCachedItem = useCallback((id: string, changes: Partial<WorkItem>) => {
    const patchRows = (rows: WorkItem[] | undefined) => rows?.map((row) => row.id === id ? { ...row, ...changes } : row);
    qc.setQueryData<WorkItem[]>(["items", accountId], (rows) => patchRows(rows));
    qc.setQueryData<{ items: WorkItem[]; empty_copy: string; cta_tree: string; cta_inbox: string; jalali_today: string; today: string }>(
      ["today", accountId],
      (snapshot) => snapshot ? { ...snapshot, items: patchRows(snapshot.items) || snapshot.items } : snapshot,
    );
    const patchPlanning = (snapshot: import("./api").PlanningTodaySnapshot | undefined) => {
      if (!snapshot) return snapshot;
      const taskPatch = (task: import("./api").PlanningTask | null) => task?.id === id ? { ...task, ...changes } : task;
      return {
        ...snapshot,
        must_win: { ...snapshot.must_win, task: taskPatch(snapshot.must_win.task) },
        must_do: snapshot.must_do.map((task) => taskPatch(task)!),
        other: snapshot.other.map((task) => taskPatch(task)!),
        alternatives: snapshot.alternatives?.map((alternative) => ({ ...alternative, task: taskPatch(alternative.task)! })),
      };
    };
    qc.setQueriesData<import("./api").PlanningTodaySnapshot>({ queryKey: ["planning-today"] }, patchPlanning);
    const planningCache = qc.getQueryData<import("./api").PlanningTodaySnapshot>(["planning-today", gregorianToday]) || cachedToday?.planning_today;
    const todayCache = qc.getQueryData<{ items: WorkItem[]; empty_copy: string; cta_tree: string; cta_inbox: string; jalali_today: string; today: string }>(["today", accountId]);
    if (accountId && todayCache && planningCache) saveCachedToday(accountId, todayCache, { planning_today: patchPlanning(planningCache), weekly_planning: planningMode }, false);
    setOpenItem((current) => current?.id === id ? { ...current, ...changes } : current);
  }, [accountId, qc, gregorianToday, cachedToday?.planning_today, planningMode]);

  useEffect(() => {
    let cancelled = false;
    const onSessionChange = (event: StorageEvent) => {
      if (event.key !== SESSION_GENERATION_KEY && event.key !== null) return;
      clearReminderHash();
      void clearNotifications();
      qc.clear();
      window.location.reload();
    };
    window.addEventListener("storage", onSessionChange);
    const start = () => restoreSession().then((ok) => {
      if (cancelled) return;
      setAuthed(ok);
      setOffline(!navigator.onLine || (ok && !getToken()));
      setSessionReady(true);
    });
    void start();
    window.addEventListener("online", start);
    return () => {
      cancelled = true;
      window.removeEventListener("storage", onSessionChange);
      window.removeEventListener("online", start);
    };
  }, [qc, sessionAttempt]);

  useEffect(() => {
    if (!accountId) {
      setOfflineOperations([]);
      return;
    }
    setOfflineOperations(readOfflineOperations(accountId));
    setLegacyCaptures(readLegacyCaptures());
    const sync = (event: StorageEvent) => {
      if (!event.key || event.key === `wg_offline_ops_v2:${accountId}` || event.key.startsWith(`wg_offline_ops_v2:${accountId}:`)) {
        setOfflineOperations(readOfflineOperations(accountId));
      }
      if (!event.key || event.key === "wg_offline_queue") setLegacyCaptures(readLegacyCaptures());
    };
    window.addEventListener("storage", sync);
    return () => window.removeEventListener("storage", sync);
  }, [accountId]);

  useEffect(() => {
    if (accountId && me?.workspace_id) saveOfflineIdentity(accountId, me.workspace_id);
  }, [accountId, me?.workspace_id]);

  useEffect(() => {
    if (accountId && !offline && todayQ.data) saveCachedToday(accountId, todayQ.data, {
      simplified_shell: featuresQ.data?.features?.simplified_shell ?? cachedToday?.simplified_shell,
      weekly_planning: featuresQ.data?.features?.weekly_planning ?? cachedToday?.weekly_planning,
      today_primary_focus: featuresQ.data?.features?.today_primary_focus ?? cachedToday?.today_primary_focus,
      planning_today: planningTodayQ.data ?? cachedToday?.planning_today,
      objectives: itemsQ.data?.filter((item) => item.okr_level === "objective"),
    });
  }, [accountId, offline, todayQ.data, featuresQ.data, planningTodayQ.data, cachedToday?.weekly_planning, cachedToday?.today_primary_focus, itemsQ.data]);

  useEffect(() => {
    const down = () => setOffline(true);
    window.addEventListener("offline", down);
    let last = notificationStatus();
    setPushDenied(last === "denied");
    setPushAsk(last === "default");
    // Back from the phone's Settings: drop the red banner and turn reminders on right away.
    const recheck = () => {
      if (document.visibilityState !== "visible") return;
      const next = notificationStatus();
      if (next === last) return;
      const regained = last === "denied" && next === "granted";
      last = next;
      setPushDenied(next === "denied");
      setPushAsk(next === "default");
      if (regained) {
        setPermissionHelpOpen(false);
        void askNotificationsRef.current("ask");
      }
    };
    document.addEventListener("visibilitychange", recheck);
    window.addEventListener("focus", recheck);
    return () => {
      window.removeEventListener("offline", down);
      document.removeEventListener("visibilitychange", recheck);
      window.removeEventListener("focus", recheck);
    };
  }, []);

  // The shell paints as soon as the session is known; each pane fills in as its data lands.
  useEffect(() => {
    if (!sessionReady || !authed) return;
    const err = meQ.error || wsQ.error || todayQ.error || itemsQ.error;
    if (err instanceof AuthError) signOut();
  }, [authed, sessionReady, meQ.error, wsQ.error, todayQ.error, itemsQ.error, signOut]);

  useEffect(() => {
    if (me && typeof me.quiet_start === "string") {
      setQuiet({ start: me.quiet_start, end: me.quiet_end });
      setMorning({ start: me.morning_start || "07:30", end: me.morning_end || "09:00" });
    }
  }, [me]);

  useEffect(() => {
    if (!enabled || offline) {
      setPushStatus(null);
      return;
    }
    let cancelled = false;
    let checking = false;
    let lastSync = 0;
    const sync = async () => {
      if (checking) return;
      checking = true;
      lastSync = Date.now();
      try {
        const status = await api.pushSubscriptionStatus(pushDevice);
        if (cancelled) return;
        setPushStatus(status);
        const next = await syncPushSubscription(status, pushDevice);
        if (!cancelled && next) setPushStatus(next);
      } catch {
        if (!cancelled) setPushStatus(null);
      } finally {
        checking = false;
      }
    };
    // Resuming the app re-checks at most every few minutes; a subscription change
    // reported by the service worker is handled right away by the effect below.
    const onVisible = () => {
      if (document.visibilityState === "visible" && Date.now() - lastSync > PUSH_RESYNC_MS) void sync();
    };
    void sync();
    window.addEventListener("focus", onVisible);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      cancelled = true;
      window.removeEventListener("focus", onVisible);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [enabled, offline, pushDevice]);

  useEffect(() => {
    if (!enabled || offline || !("serviceWorker" in navigator)) return;
    const reconcile = async () => {
      try {
        const status = await api.pushSubscriptionStatus(pushDevice);
        const next = await syncPushSubscription(status, pushDevice);
        if (next) setPushStatus(next);
      } catch {
        /* The next focus/visibility pass will retry without claiming delivery. */
      }
    };
    const onMessage = (event: MessageEvent) => {
      if (event.data?.type === "push-subscription-changed") void reconcile();
    };
    navigator.serviceWorker.addEventListener("message", onMessage);
    return () => navigator.serviceWorker.removeEventListener("message", onMessage);
  }, [enabled, offline, pushDevice]);

  // A reminder button (انجام شد / تعویق) changed an item while the app was open in the background,
  // or a reminder arrived while the app is on screen: show the quick card in place.
  // A notification was tapped while the app is running: show what it was about (quick card,
  // item, morning/night sheet) by rewriting the URL and re-running the link effects below.
  const applyPushTarget = useCallback((raw: unknown) => {
    const target = safeAppTarget(raw);
    if (!target) return;
    window.history.replaceState({}, "", target);
    handledPushLinkRef.current = false;
    handledItemLinkRef.current = false;
    setPushLinkTick((tick) => tick + 1);
  }, []);

  useEffect(() => {
    if (!("serviceWorker" in navigator)) return;
    const onMessage = (event: MessageEvent) => {
      if (event.data?.type === "push-item-acted") void refresh();
      if (event.data?.type === "push-reminder" && typeof event.data.token === "string" && document.visibilityState === "visible") {
        setReminderToken(event.data.token);
      }
      if (event.data?.type === "open-from-push") {
        void clearPendingOpen();
        applyPushTarget(event.data.target);
      }
    };
    navigator.serviceWorker.addEventListener("message", onMessage);
    return () => navigator.serviceWorker.removeEventListener("message", onMessage);
  }, [refresh, applyPushTarget]);

  // The same tap, left by the service worker for a window that was asleep and missed the
  // message. A cold start that already opened at the tap's URL just drops it.
  useEffect(() => {
    if (!enabled) return;
    const consume = async () => {
      if (document.visibilityState !== "visible") return;
      const target = await takePendingOpen();
      if (!target || target === startLocationRef.current) return;
      applyPushTarget(target);
    };
    void consume();
    document.addEventListener("visibilitychange", consume);
    window.addEventListener("focus", consume);
    return () => {
      document.removeEventListener("visibilitychange", consume);
      window.removeEventListener("focus", consume);
    };
  }, [enabled, applyPushTarget]);

  // Coming back to the app (or a new day starting while it is open) reloads the work data.
  // An installed window left open overnight used to keep showing yesterday's Today.
  useEffect(() => {
    if (!enabled || offline) return;
    const check = (fromTimer: boolean) => {
      if (document.visibilityState !== "visible") return;
      const now = Date.now();
      // The minute timer only acts on a new day; focus/visibility also act on time away.
      const due = shouldRefreshOnResume({
        lastRefreshAt: fromTimer ? now : lastWorkRefreshRef.current,
        now,
        shownDay: gregorianToday,
        deviceDay: localIsoDate(accountTimeZone(), new Date(now)),
      });
      if (!due && !(fromTimer && gregorianToday && localIsoDate(accountTimeZone(), new Date(now)) > gregorianToday && now - lastWorkRefreshRef.current > 120_000)) return;
      lastWorkRefreshRef.current = now;
      void refresh();
    };
    const onResume = () => check(false);
    const timer = window.setInterval(() => check(true), 60_000);
    document.addEventListener("visibilitychange", onResume);
    window.addEventListener("focus", onResume);
    window.addEventListener("pageshow", onResume);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onResume);
      window.removeEventListener("focus", onResume);
      window.removeEventListener("pageshow", onResume);
    };
  }, [enabled, offline, gregorianToday, refresh]);

  // «مرور صبح» / «جمع‌بندی شب» tap: open the sheet that acts on it.
  useEffect(() => {
    if (!enabled) return;
    const params = new URLSearchParams(window.location.search);
    const kind = digestFromSearch(window.location.search);
    if (!kind) return;
    setTab("today");
    setDigest(kind);
    ["summary", "tab", "day"].forEach((key) => params.delete(key));
    const query = params.toString();
    window.history.replaceState({}, "", `${window.location.pathname}${query ? `?${query}` : ""}${window.location.hash}`);
  }, [enabled, pushLinkTick]);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const deliveryId = params.get("wg_push_delivery_id");
    const deliveryKind = params.get("wg_push_delivery_kind") as "morning_digest" | "night_summary" | "item_reminder" | "release_update" | null;
    const localDate = params.get("wg_push_local_date");
    const releaseVersion = params.get("wg_release_version") || params.get("release_version") || undefined;
    if (!enabled || !deliveryId || !deliveryKind || (deliveryKind !== "release_update" && !localDate)) return;
    void api.pushEvent({
      event: "click",
      delivery_id: deliveryId,
      delivery_kind: deliveryKind,
      ...(localDate ? { local_date: localDate } : {}),
      ...(releaseVersion ? { release_version: releaseVersion } : {}),
    }).catch(() => undefined);
    params.delete("wg_push_delivery_id");
    params.delete("wg_push_delivery_kind");
    params.delete("wg_push_local_date");
    params.delete("wg_release_version");
    const query = params.toString();
    window.history.replaceState({}, "", `${window.location.pathname}${query ? `?${query}` : ""}${window.location.hash}`);
  }, [enabled, pushLinkTick]);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (!enabled || params.get("focus") !== "must-win" || handledPushLinkRef.current) return;
    if (tab !== "today") {
      setTab("today");
      return;
    }
    const card = document.getElementById("must-win-card");
    if (!card) return;
    handledPushLinkRef.current = true;
    window.requestAnimationFrame(() => card.scrollIntoView({ behavior: "smooth", block: "start" }));
    params.delete("focus");
    params.delete("day");
    params.delete("tab");
    const query = params.toString();
    window.history.replaceState({}, "", `${window.location.pathname}${query ? `?${query}` : ""}${window.location.hash}`);
  }, [enabled, tab, planningTodayQ.dataUpdatedAt, featuresQ.dataUpdatedAt, pushLinkTick]);

  // A reminder tap opens the app at #remind=<token>. An already-open app may only see the
  // fragment change (no reload), so read it on start and on every hashchange.
  useEffect(() => {
    if (!enabled) return;
    const readReminderHash = () => {
      if (!window.location.hash.startsWith("#remind=")) return;
      const fragment = new URLSearchParams(window.location.hash.slice(1));
      const token = fragment.get("remind");
      if (!token) return;
      setReminderToken(token);
      setReminderItemId(fragment.get("item"));
      window.history.replaceState({}, "", `${window.location.pathname}${window.location.search}`);
    };
    readReminderHash();
    window.addEventListener("hashchange", readReminderHash);
    return () => window.removeEventListener("hashchange", readReminderHash);
  }, [enabled, pushLinkTick]);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const itemId = params.get("item");
    if (!enabled || !itemId || handledItemLinkRef.current || itemsQ.isPending) return;
    const item = items.find((candidate) => candidate.id === itemId);
    if (!item) {
      if (!itemsQ.isSuccess) return;
      handledItemLinkRef.current = true;
      params.delete("item");
      const query = params.toString();
      window.history.replaceState({}, "", `${window.location.pathname}${query ? `?${query}` : ""}${window.location.hash}`);
      return;
    }
    handledItemLinkRef.current = true;
    setTab("today");
    setOpenItem(item);
    params.delete("item");
    const query = params.toString();
    window.history.replaceState({}, "", `${window.location.pathname}${query ? `?${query}` : ""}${window.location.hash}`);
  }, [enabled, items, itemsQ.isPending, itemsQ.isSuccess, pushLinkTick]);

  useEffect(() => {
    if (!authed || offline || !accountId || !offlineWorkspace || draft) return;
    const signature = offlineOperations.filter((row) => row.status === "pending").map((row) => row.operation_id).join("|");
    if (!signature) return;
    let cancelled = false;
    const generation = sessionGeneration();
    let retryTimer: number | undefined;
    void withOfflineReplayLock(accountId, async () => {
      const blockedTargets = new Set<string>();
      const stored = readOfflineOperations(accountId);
      stored.filter((row) => row.workspace_id !== offlineWorkspace && row.status === "pending").forEach((row) => updateOfflineOperation(accountId, row.operation_id, {
        status: "conflicted", error_code: "workspace_mismatch", error_message: "حساب یا فضای کاری این عملیات با حساب فعلی هماهنگ نیست؛ تغییری ارسال نشد.",
      }));
      const initial = readOfflineOperations(accountId)
        .filter((row) => row.workspace_id === offlineWorkspace && row.status === "pending")
        .sort((a, b) => a.client_at.localeCompare(b.client_at));
      for (const row of initial) {
        if (cancelled) return;
        if (row.target_id && blockedTargets.has(row.target_id)) {
          updateOfflineOperation(accountId, row.operation_id, { status: "conflicted", error_code: "blocked_by_prior_change", error_message: "ابتدا تغییر قبلی همین کارت را بررسی کنید." });
          continue;
        }
        const current = readOfflineOperations(accountId).find((candidate) => candidate.operation_id === row.operation_id);
        if (!current || current.status !== "pending") continue;
        try {
          assertSessionCurrent(generation);
          if (current.kind === "capture") {
            const submission = captureSubmission(current.payload, current.operation_id);
            let accepted = current.payload.accepted as Record<string, unknown> | undefined;
            let draftId = current.payload.draft_id as string | undefined;
            if (!accepted || !draftId) {
              const capture = await api.capture(submission);
              if (cancelled) return;
              assertSessionCurrent(generation);
              draftId = capture.draft_id;
              accepted = captureAccepted(capture.proposal, current.payload);
              if (!isSimpleCapture(accepted) || requiresDecisionReview(capture.decision)) {
                updateOfflineOperation(accountId, current.operation_id, { status: "rejected", error_code: "confirmation_required", error_message: "پیشنهاد به تأیید نیاز دارد. برای دیدن دوبارهٔ پیشنهاد، تلاش دوباره را بزنید." });
                setDraft({
                  id: draftId, kind: "capture", proposal: accepted, decision: capture.decision,
                  remindTime: submission.remind_time || null, offlineOperationId: current.operation_id,
                });
                syncOfflineQueueState();
                break;
              }
              updateOfflineOperation(accountId, current.operation_id, { payload: { ...current.payload, draft_id: draftId, accepted } });
            }
            await api.applyDraft(draftId, accepted, current.operation_id, ...(current.payload.resolve_decision === true ? [true] as const : []));
            setPendingRemindTime((value) => value === (typeof current.payload.remind_time === "string" ? current.payload.remind_time : null) ? null : value);
          } else if (current.kind === "patch") {
            const result = await api.patchItem(current.target_id!, { ...current.payload, updated_at: current.expected_revision, idempotency_key: current.operation_id });
            const remaining = readOfflineOperations(accountId).filter((candidate) => candidate.status === "pending" && candidate.target_id === current.target_id && candidate.operation_id !== current.operation_id);
            for (const later of remaining) {
              updateOfflineOperation(accountId, later.operation_id, {
                expected_revision: result.updated_at,
                ...(later.kind === "checkin" ? { payload: { ...later.payload, expected_updated_at: result.updated_at } } : {}),
              });
            }
          } else if (current.kind === "checkin") {
            const result = await api.createCheckIn({
              ...(current.payload as unknown as import("./api").CreateCheckInPayload),
              task_id: current.target_id!,
              expected_updated_at: current.expected_revision || String(current.payload.expected_updated_at || ""),
              idempotency_key: current.operation_id,
            });
            const remaining = readOfflineOperations(accountId).filter((candidate) => candidate.status === "pending" && candidate.target_id === current.target_id && candidate.operation_id !== current.operation_id);
            for (const later of remaining) updateOfflineOperation(accountId, later.operation_id, { expected_revision: result.task.updated_at, ...(later.kind === "checkin" ? { payload: { ...later.payload, expected_updated_at: result.task.updated_at } } : {}) });
          } else if (current.kind === "primary_focus") {
            await api.setPrimaryFocus(String(current.payload.objective_id || "") || null, String(current.payload.expected_assignment_id || "") || null, current.operation_id);
          } else if (current.kind === "commitment") {
            const body = {
              task_id: current.target_id!,
              date: String(current.payload.date),
              expected_commitment_id: typeof current.payload.expected_commitment_id === "string" ? current.payload.expected_commitment_id : null,
              source: "daily_recommendation" as const,
              idempotency_key: current.operation_id,
            };
            if (current.payload.action === "start") await api.startCommitment(body);
            else await api.setCommitment(body);
          }
          updateOfflineOperation(accountId, current.operation_id, { status: "synced", error_code: undefined, error_message: undefined });
        } catch (error) {
          if (error instanceof AuthError) {
            signOut();
            break;
          }
          const status = typeof error === "object" && error && "status" in error ? Number((error as { status?: unknown }).status) : 0;
          const code = typeof error === "object" && error && "code" in error ? String((error as { code?: unknown }).code || "") : "";
          if (status === 409 && code === "stale_revision" && current.kind === "patch" && current.target_id) {
            try {
              const serverItem = (await api.items()).find((item) => item.id === current.target_id);
              const alreadyApplied = serverItem && Object.entries(current.payload).every(([field, value]) => serverItem[field as keyof WorkItem] === value);
              if (serverItem && alreadyApplied) {
                updateOfflineOperation(accountId, current.operation_id, { status: "synced", expected_revision: serverItem.updated_at, error_code: undefined, error_message: undefined });
                continue;
              }
            } catch { /* leave an explicit conflict below */ }
          }
          if (status === 409 && ["idempotency_in_progress", "session_changed"].includes(code)) break;
          if (status === 409) {
            updateOfflineOperation(accountId, current.operation_id, { status: "conflicted", error_code: code || "revision_conflict", error_message: error instanceof Error ? error.message : "وضعیت روی سرور تغییر کرده است." });
            if (current.target_id) blockedTargets.add(current.target_id);
            continue;
          }
          if (status === 400 || status === 403 || status === 404 || status === 422) {
            updateOfflineOperation(accountId, current.operation_id, { status: "rejected", error_code: code || `http_${status}`, error_message: error instanceof Error ? error.message : "سرور این تغییر را نپذیرفت." });
            if (current.target_id) blockedTargets.add(current.target_id);
            continue;
          }
          // Network, expired auth, rate limit, and server errors stay pending for a later retry.
          break;
        }
      }
      if (!cancelled) {
        setOfflineOperations(readOfflineOperations(accountId));
        await refresh();
      }
    }).catch(() => undefined).finally(() => {
      if (cancelled) return;
      if (!readOfflineOperations(accountId).some((row) => row.status === "pending")) {
        replayFailures.current = 0;
        return;
      }
      const delay = Math.min(60_000, 1000 * 2 ** Math.min(replayFailures.current++, 6));
      retryTimer = window.setTimeout(() => setReplayWake((wake) => wake + 1), delay);
    });
    return () => { cancelled = true; window.clearTimeout(retryTimer); };
  }, [authed, offline, accountId, offlineWorkspace, refresh, signOut, draft?.id, replayWake, offlineOperations.map((row) => `${row.operation_id}:${row.status}`).join("|")]);

  const remindersPrimed = useRef<string | null>(null);
  useEffect(() => {
    if (!authed || !remindersQ.data || !accountId) return;
    const seenKey = `wg_reminder_seen:${accountId}`;
    const loadSeen = () => {
      try {
        const raw = JSON.parse(localStorage.getItem(seenKey) || "[]") as unknown;
        return new Set(Array.isArray(raw) ? raw.map(String) : []);
      } catch {
        return new Set<string>();
      }
    };
    const saveSeen = (s: Set<string>) => {
      localStorage.setItem(seenKey, JSON.stringify([...s].slice(-200)));
    };
    const kindTitle: Record<string, string> = {
      due_today: "سررسید امروز",
      overdue: "عقب‌افتاده",
      kr_stale: "نتیجه کلیدی بدون به‌روزرسانی",
      inbox_rotting: "ورودی مانده",
      weekly_review: "مرور هفتگی",
    };
    let cancelled = false;
    const tick = async () => {
      if (liveCoachRef.current) return;
      if (notificationStatus() !== "granted") return;
      try {
        const r = remindersQ.data!;
        const seen = loadSeen();
        for (const row of r.reminders) {
          if (cancelled) return;
          // Wait until remind_time (if any) has passed — do not mark seen early.
          if (row.ready === false) continue;
          const key = `${row.kind}:${row.work_item_id || ""}:${row.fire_on}${row.remind_time ? `:${row.remind_time}` : ""}`;
          if (seen.has(key)) continue;
          // The server already put it on this phone: nothing left to do for this row.
          if (row.server_delivery?.status === "sent") {
            seen.add(key);
            continue;
          }
          const foregroundFallback = pushStatus?.available !== true
            || pushStatus?.subscribed !== true
            || pushStatus?.morning_digest_enabled === false;
          // Quiet hours, or a server reminder still pending: keep watching instead of marking it
          // seen, so it still shows after quiet hours or if the server ends up not sending it.
          if (row.quiet_suppressed || !shouldNotifyLocally(row, { foregroundFallback })) continue;
          seen.add(key);
          if (remindersPrimed.current === accountId) {
            const mustWinId = planningTodayQ.data?.must_win?.task?.id;
            const notificationTag = pushStatus?.subscribed && row.work_item_id && row.work_item_id === mustWinId
              ? `must-win:${row.fire_on}`
              : key;
            await notifyUser({
              title: kindTitle[row.kind] || "یادآوری",
              body: row.title,
              tag: notificationTag,
              url: row.work_item_id ? `/?item=${encodeURIComponent(row.work_item_id)}` : "/?tab=today",
            });
          }
        }
        saveSeen(seen);
        remindersPrimed.current = accountId;
      } catch {
        /* still logged in next tick */
      }
    };
    void tick();
    return () => { cancelled = true; };
  }, [authed, accountId, remindersQ.dataUpdatedAt, pushStatus?.subscribed, pushStatus?.available, pushStatus?.morning_digest_enabled, planningTodayQ.data?.must_win?.task?.id]);

  const flash = (id: string | undefined, msg: string, isError = false) => {
    if (id) {
      setHighlightId(id);
      window.setTimeout(() => setHighlightId((cur) => (cur === id ? null : cur)), 4000);
    }
    setBannerErr(isError);
    setErrorBanner(msg);
    window.setTimeout(() => setErrorBanner((cur) => (cur === msg ? "" : cur)), 3500);
  };

  const pickCalendarDay = useCallback(
    (g: string, jalaliPretty: string) => {
      setPendingDue(g);
      setPendingDueLabel(g && gregorianToday && g === gregorianToday ? null : jalaliPretty);
    },
    [gregorianToday]
  );

  const applyPushStatus = (n: NotifStatus) => {
    setPushDenied(n === "denied");
    setPushAsk(n === "default");
  };

  const askNotifications = async (mode: "ask" | "test" = "ask") => {
    const previous = notificationStatus();
    const n = await requestNotifications();
    if (previous === "default" && n !== "unsupported") void api.reportNotification({ kind: "permission", result: n }).catch(() => undefined);
    applyPushStatus(n);
    if (n === "granted") {
      setPushOptedOut(pushDevice, false);
      const pushEnabled = featuresQ.data?.features?.web_push === true;
      let scheduled = pushStatus?.subscribed === true;
      let scheduleError = false;
      if (pushEnabled && pushSupported()) {
        try {
          const status = await api.pushSubscriptionStatus(pushDevice);
          if (status.available && status.public_key) {
            const subscription = await subscribeForWebPush(status.public_key, pushDevice);
            await api.registerPushSubscription(subscription);
            const next = await api.pushSubscriptionStatus(pushDevice);
            setPushStatus(next);
            scheduled = next.subscribed;
            void qc.invalidateQueries({ queryKey: ["reminders", accountId] });
          } else {
            scheduled = false;
          }
        } catch (error) {
          const message = error instanceof Error ? error.message : "اعلان روزانه فعال نشد.";
          flash(undefined, `${message} یادآوری هنگام باز بودن برنامه همچنان در دسترس است.`, true);
          scheduleError = true;
        }
      }
      const shouldSendTest = mode === "test" || previous === "default";
      if (shouldSendTest && scheduled && !scheduleError) {
        // A real push: server → Google/Apple → this phone, the same road a reminder takes.
        let result: PushTestResult = "server_failed";
        try {
          const sent = await api.pushTest(pushDevice);
          result = sent.accepted ? "server" : "server_failed";
          if (sent.accepted) flash(undefined, "یک یادآوری آزمایشی از سرور فرستاده شد؛ باید تا چند ثانیه برسد. اگر نرسید، یادآوری کارها هم روی این گوشی نمی‌رسد.");
          else flash(undefined, sent.detail || "سرور نتوانست یادآوری آزمایشی را بفرستد.", true);
        } catch (error) {
          flash(undefined, error instanceof Error ? error.message : "سرور نتوانست یادآوری آزمایشی را بفرستد.", true);
        }
        setLastTestResult(result);
        try { localStorage.setItem(`wg_push_test_result:${pushDevice}`, result); } catch { /* storage is optional */ }
        void api.reportNotification({ kind: "test", result: result === "server" ? "requested" : "failed" }).catch(() => undefined);
      } else if (shouldSendTest) {
        const ok = await pingTestNotification();
        setLastTestResult(ok ? "shown" : "failed");
        try { localStorage.setItem(`wg_push_test_result:${pushDevice}`, ok ? "shown" : "failed"); } catch { /* storage is optional */ }
        void api.reportNotification({ kind: "test", result: ok ? "requested" : "failed" }).catch(() => undefined);
        if (!scheduleError) {
          if (scheduled) flash(undefined, ok ? "اعلان روزانه فعال شد؛ یک اعلان آزمایشی روی دستگاه فرستاده شد." : "اعلان روزانه فعال شد.");
          else flash(undefined, ok ? "یک اعلان آزمایشی فرستاده شد؛ یادآوری هنگام باز بودن برنامه فعال است." : "یادآوری هنگام باز بودن برنامه فعال است.");
        }
      } else {
        if (!scheduleError) flash(undefined, scheduled ? "اعلان روزانه فعال شد." : "یادآوری هنگام باز بودن برنامه روشن شد.");
      }
    } else if (n === "denied") flash(undefined, "مجوز یادآوری رد شد", true);
    else if (n === "unsupported") flash(undefined, "این مرورگر یادآوری ندارد", true);
    return n;
  };

  askNotificationsRef.current = askNotifications;

  const disableScheduledPush = async () => {
    try {
      setPushOptedOut(pushDevice, true);
      await api.revokePushSubscription(pushDevice);
      await unsubscribeWebPush();
      setPushStatus((current) => current ? { ...current, subscribed: false, daily_enabled: false } : current);
      void qc.invalidateQueries({ queryKey: ["reminders", accountId] });
      flash(undefined, "اعلان روزانه این دستگاه خاموش شد.");
    } catch (error) {
      flash(undefined, error instanceof Error ? error.message : "اعلان روزانه خاموش نشد.", true);
    }
  };

  const disablePushBeforeLogout = async () => {
    try {
      await api.revokePushSubscription(pushDevice);
    } catch {
      /* local unsubscribe still prevents this browser from receiving future pushes */
    }
    await unsubscribeWebPush();
  };

  const applySimple = async (
    draftId: string,
    proposal: Record<string, unknown>,
    opts?: { due?: string | null; planned?: string | null; keepTab?: boolean; remindTime?: string | null; idempotencyKey?: string; resolveDecision?: boolean; exact?: boolean; beforeApply?: (accepted: Record<string, unknown>) => void }
  ) => {
    const p = { ...proposal };
    const hasDueOverride = Boolean(opts && Object.prototype.hasOwnProperty.call(opts, "due"));
    const due = hasDueOverride ? (opts?.due ?? null) : (typeof p.due_on === "string" ? p.due_on : null);
    const planned = opts && Object.prototype.hasOwnProperty.call(opts, "planned")
      ? (opts.planned ?? null)
      : (typeof p.planned_on === "string" ? p.planned_on : null);
    if (!opts?.exact) {
      if (hasDueOverride) p.due_on = due;
      else if (!due && !planned) p.due_on = gregorianToday;
      if (planned) p.planned_on = planned;
      const remind = opts && "remindTime" in opts ? opts.remindTime : pendingRemindTime;
      if (remind) p.remind_time = remind;
      else delete p.remind_time;
      if (!p.okr_level) p.okr_level = "task";
      if (!p.status) p.status = "in_progress";
    }
    opts?.beforeApply?.(p);
    const created = (await api.applyDraft(draftId, p, opts?.idempotencyKey || draftId, ...(opts?.resolveDecision ? [true] as const : []))) as WorkItem & { id?: string; goal_suggestion?: GoalSuggestionReceipt | null };
    const clearAppliedReminder = () => {
      if (opts && "remindTime" in opts) {
        setPendingRemindTime((value) => value === opts.remindTime ? null : value);
      } else {
        setPendingRemindTime(null);
      }
    };
    if (tab !== "calendar") {
      setPendingDue(null);
      setPendingDueLabel(null);
    }
    const stay = Boolean(opts?.keepTab);
    if (!stay && tab !== "tree") setTab("today");
    clearAppliedReminder();
    const dest = planned && planned !== gregorianToday
      ? "برای روز انجام برنامه‌ریزی شد"
      : due && due !== gregorianToday ? "با سررسید اضافه شد" : "به امروز اضافه شد";
    flash(created?.id, dest);
    if (created?.goal_suggestion?.status === "ready" && created.goal_suggestion.draft_id && created.id) {
      setGoalSuggestion({ receipt: created.goal_suggestion, item: created });
    }
    await refresh();
  };

  const lastCaptureAttempt = useRef<{ key: string; input: string; payload: Record<string, unknown> } | null>(null);
  const capture = async (title: string): Promise<"saved" | "queued" | "review" | "failed"> => {
    const onCalendar = tab === "calendar";
    const submission = {
      title,
      due_on: onCalendar && !personalDatesEnabled ? pendingDue : null,
      planned_on: onCalendar && personalDatesEnabled ? pendingDue : null,
      remind_time: pendingRemindTime,
    };
    const input = JSON.stringify([accountId, submission]);
    const attempt = lastCaptureAttempt.current?.input === input ? lastCaptureAttempt.current : {
      key: crypto.randomUUID(), input,
      payload: { ...submission, personal_dates: personalDatesEnabled, fallback_due_on: gregorianToday || null },
    };
    lastCaptureAttempt.current = attempt;
    const queue = () => {
      const row = queueOperation({
        operation_id: attempt.key, kind: "capture", target_id: null, local_ref: `local:${attempt.key}`,
        payload: attempt.payload, expected_revision: null,
      });
      if (!row) return "failed";
      lastCaptureAttempt.current = null;
      flash(undefined, "در دستگاه ذخیره شد؛ پس از اتصال همگام می‌شود.");
      return "queued";
    };
    if (offline) return queue();
    try {
      if (!attempt.payload.accepted || !attempt.payload.draft_id) {
        const d = await api.capture(captureSubmission(attempt.payload, attempt.key));
        const accepted = captureAccepted(d.proposal, attempt.payload);
        if (!isSimpleCapture(accepted) || requiresDecisionReview(d.decision)) {
          setDraft({ id: d.draft_id, kind: "capture", proposal: accepted, remindTime: submission.remind_time, decision: d.decision });
          lastCaptureAttempt.current = null;
          return "review";
        }
        attempt.payload = { ...attempt.payload, draft_id: d.draft_id, accepted };
      }
      const p = attempt.payload.accepted as Record<string, unknown>;
      await applySimple(String(attempt.payload.draft_id), p, {
        due: typeof p.due_on === "string" ? p.due_on : null,
        planned: typeof p.planned_on === "string" ? p.planned_on : null,
        keepTab: onCalendar && (p.planned_on || p.due_on) !== gregorianToday,
        remindTime: submission.remind_time,
        idempotencyKey: attempt.key,
        exact: true,
      });
      lastCaptureAttempt.current = null;
      return "saved";
    } catch (error) {
      const status = (error as { status?: number })?.status;
      const code = (error as { code?: string })?.code;
      if (status && status < 500 && status !== 429 && code !== "idempotency_in_progress") {
        flash(undefined, error instanceof Error ? error.message : "کار ثبت نشد.", true);
        return "failed";
      }
      return queue();
    }
  };

  const createInTree = async (body: import("./components/TreeView").NewTreeItem) => {
    const payload: Record<string, unknown> = {
      title: body.title,
      okr_level: body.okr_level,
      ...(body.is_project ? { is_project: true } : {}),
      ...(body.recurrence ? { recurrence: body.recurrence, remind_time: body.remind_time } : {}),
    };
    if (body.parent_id) payload.parent_id = body.parent_id;
    if (body.okr_level === "task") payload.due_on = gregorianToday;
    try {
      await api.createItem(payload);
      flash(undefined, "ساخته شد");
      await refresh();
    } catch (e) {
      const msg = e instanceof Error ? e.message : "ساخته نشد";
      flash(undefined, msg, true);
      throw e;
    }
  };

  const reparentInTree = async (childId: string, parentId: string) => {
    try {
      const current = itemsRef.current.find((i) => i.id === childId);
      await api.patchItem(childId, { parent_id: parentId, updated_at: current?.updated_at });
      await refresh();
    } catch (e) {
      flash(undefined, e instanceof Error ? e.message : "جابه‌جا نشد", true);
      await refresh();
    }
  };

  const proposeAttach = async (childId: string, parentId: string, previousDraftId?: string) => {
    setAttachBusy(true);
    const operation = `${childId}:${parentId}:${previousDraftId || "initial"}`;
    const idempotencyKey = attachIdempotencyRef.current.get(operation) || crypto.randomUUID();
    attachIdempotencyRef.current.set(operation, idempotencyKey);
    try {
      const started = await api.proposeAttach({
        child_id: childId,
        parent_id: parentId,
        previous_draft_id: previousDraftId,
        idempotency_key: idempotencyKey,
      });
      if ("draft_id" in started) {
        attachIdempotencyRef.current.delete(operation);
        setDraft({ id: started.draft_id, kind: "attach", proposal: started.proposal, decision: started.decision });
      } else {
        const timeoutAt = Date.now() + 600_000;
        let result = started;
        while (Date.now() < timeoutAt) {
          if (result.status === "succeeded" && result.draft) {
            attachIdempotencyRef.current.delete(operation);
            setDraft({
              id: result.draft.draft_id,
              kind: "attach",
              proposal: result.draft.proposal,
              decision: result.draft.decision,
            });
            return;
          }
          if (result.status === "failed" || result.status === "dead") {
            attachIdempotencyRef.current.delete(operation);
            const message = result.error_code === "stale_source"
              ? "ساختار تغییر کرد؛ دوباره تلاش کنید."
              : "پیشنهاد آماده نشد؛ دوباره تلاش کنید.";
            throw new Error(message);
          }
          await new Promise((resolve) => window.setTimeout(resolve, result.poll_after_ms || 1200));
          result = await api.proposalJob(started.job_id);
        }
        throw new Error("آماده‌سازی پیشنهاد طول کشید؛ دوباره وضعیت را بررسی کنید.");
      }
    } catch (e) {
      flash(undefined, e instanceof Error ? e.message : "پیشنهاد نشد", true);
    } finally {
      setAttachBusy(false);
    }
  };

  const rejectAttach = async () => {
    if (!draft || draft.kind !== "attach") return;
    const childId = String(draft.proposal.child_id || "");
    const parentId = String(draft.proposal.parent_id || "");
    const prev = draft.id;
    try {
      await api.rejectDraft(prev);
    } catch {
      /* still retry */
    }
    setDraft(null);
    if (childId && parentId) await proposeAttach(childId, parentId, prev);
  };

  const openGoalSuggestion = () => {
    if (!goalSuggestion) return;
    setOpenItem(goalSuggestion.item);
    setGoalSuggestionConfirm(true);
  };

  const rejectGoalSuggestion = async () => {
    const current = goalSuggestion;
    if (!current?.receipt.draft_id) return;
    try {
      await api.rejectDraft(current.receipt.draft_id);
    } catch {
      /* Dismiss locally even if the receipt already expired. */
    }
    setGoalSuggestionConfirm(false);
    setGoalSuggestion(null);
  };

  const applyGoalSuggestion = async (resolveDecision = false) => {
    const current = goalSuggestion;
    const receipt = current?.receipt;
    if (!receipt?.draft_id || !receipt.child_id || !receipt.parent_id) return;
    try {
      const updated = await api.applyDraft(receipt.draft_id, {
        action: "reparent",
        child_id: receipt.child_id,
        parent_id: receipt.parent_id,
        confidence: receipt.confidence,
        reason: receipt.reason,
        source: receipt.source,
      }, receipt.draft_id, ...(resolveDecision ? [true] as const : [])) as WorkItem;
      setGoalSuggestionConfirm(false);
      setGoalSuggestion(null);
      setOpenItem(updated);
      flash(updated.id, "به مسیر هدف وصل شد.");
      await refresh();
    } catch (error) {
      flash(undefined, error instanceof Error ? error.message : "پیشنهاد دیگر معتبر نیست.", true);
      setGoalSuggestionConfirm(false);
      setGoalSuggestion(null);
    }
  };

  const applyDraft = async (resolveDecision = false) => {
    if (!draft) return;
    if (draft.kind === "attach") {
      try {
        await api.applyDraft(draft.id, draft.proposal, draft.id, ...(resolveDecision ? [true] as const : []));
        setDraft(null);
        flash(undefined, "ساختار به‌روز شد");
        refresh();
      } catch (e) {
        flash(undefined, e instanceof Error ? e.message : "اعمال نشد", true);
      }
      return;
    }
    const hasDraftDue = Object.prototype.hasOwnProperty.call(draft.proposal, "due_on");
    const acceptedDue = hasDraftDue ? (typeof draft.proposal.due_on === "string" ? draft.proposal.due_on : null) : (pendingDue || gregorianToday);
    const acceptedPlanned = typeof draft.proposal.planned_on === "string" ? draft.proposal.planned_on : null;
    await applySimple(draft.id, draft.proposal, {
      due: acceptedDue,
      planned: acceptedPlanned,
      keepTab: tab === "calendar" && (acceptedPlanned || acceptedDue) !== gregorianToday,
      remindTime: draft.remindTime ?? (tab === "calendar" ? pendingRemindTime : null),
      idempotencyKey: draft.offlineOperationId || draft.id,
      resolveDecision,
      beforeApply: (accepted) => {
        if (!draft.offlineOperationId || !accountId || draft.kind !== "capture") return;
        const row = readOfflineOperations(accountId).find((candidate) => candidate.operation_id === draft.offlineOperationId);
        if (row) updateOfflineOperation(accountId, row.operation_id, {
          payload: { ...row.payload, draft_id: draft.id, accepted, resolve_decision: resolveDecision },
        });
      },
    });
    if (draft.offlineOperationId && accountId) {
      updateOfflineOperation(accountId, draft.offlineOperationId, { status: "synced", error_code: "", error_message: "" });
      syncOfflineQueueState();
    }
    setDraft(null);
  };

  const patchChain = useRef(Promise.resolve());
  const patch = (id: string, body: Record<string, unknown>, revisionOverride?: string, levelOverride?: OkrLevel | null) => {
    if (offline) {
      const allowed = new Set(["title", "body", "due_on", "defer_on", "importance", "urgency", "priority", "user_pin_rank", "remind_time", "estimated_minutes"]);
      const current = openRef.current?.id === id ? openRef.current : itemsRef.current.find((item) => item.id === id) || todayItems.find((item) => item.id === id);
      const level = current?.okr_level ?? levelOverride;
      const safeStatus = level !== "task" && Object.keys(body).length === 1 && body.status === "done";
      if (!Object.keys(body).length || (!safeStatus && Object.keys(body).some((field) => !allowed.has(field)))) {
        flash(undefined, "این تغییر به اتصال نیاز دارد؛ تغییر ساختاری و مقدار نتیجهٔ کلیدی آفلاین ثبت نمی‌شود.", true);
        return Promise.reject(new Error("این تغییر به اتصال نیاز دارد."));
      }
      if (!current && !revisionOverride) {
        flash(undefined, "نسخهٔ ذخیره‌شدهٔ این کارت پیدا نشد.", true);
        return Promise.reject(new Error("نسخهٔ ذخیره‌شدهٔ کارت پیدا نشد."));
      }
      const pending = accountId && readOfflineOperations(accountId).find((row) => row.status === "pending" && row.kind === "patch" && row.target_id === id);
      try {
        if (pending && accountId) {
          updateOfflineOperation(accountId, pending.operation_id, { payload: { ...pending.payload, ...body } });
          syncOfflineQueueState();
        } else {
          const queued = queueOperation({ kind: "patch", target_id: id, local_ref: null, payload: body, expected_revision: current?.updated_at || revisionOverride || null });
          if (!queued) return Promise.reject(new Error("تغییر در صف دستگاه ذخیره نشد."));
        }
      } catch {
        flash(undefined, "تغییر در صف دستگاه ذخیره نشد.", true);
        return Promise.reject(new Error("تغییر در صف دستگاه ذخیره نشد."));
      }
      const optimistic = current ? { ...current, ...body } as WorkItem : null;
      if (optimistic && (typeof body.due_on === "string" || body.due_on === null)) optimistic.jalali_due = { iso: body.due_on as string | null, pretty: body.due_on ? prettyIso(String(body.due_on)) : null };
      if (optimistic && (typeof body.defer_on === "string" || body.defer_on === null)) optimistic.jalali_defer = { iso: body.defer_on as string | null, pretty: body.defer_on ? prettyIso(String(body.defer_on)) : null };
      if (optimistic) updateCachedItem(id, optimistic);
      flash(undefined, "تغییر موقت است و پس از اتصال بررسی می‌شود.");
      return Promise.resolve(optimistic as WorkItem);
    }
    const generation = sessionGeneration();
    const run = patchChain.current.then(async () => {
      assertSessionCurrent(generation);
      const current = openRef.current?.id === id ? openRef.current : itemsRef.current.find((i) => i.id === id);
      const payload = { ...body };
      if ((revisionOverride || current?.updated_at) && !("updated_at" in payload)) payload.updated_at = revisionOverride || current?.updated_at;
      const updated = await api.patchItem(id, payload);
      if (updated.closure_undo_token && typeof body.status === "string") {
        // Any screen that completes an initiative gets the same receipt and undo.
        if (undoTimerRef.current) window.clearTimeout(undoTimerRef.current);
        setUndoState({
          id, title: updated.title, previousStatus: (current?.status || "in_progress") as Status,
          expectedUpdatedAt: updated.updated_at, closureUndoToken: updated.closure_undo_token,
          stoppedCount: updated.stopped_routines?.length ?? 0,
        });
        undoTimerRef.current = window.setTimeout(() => setUndoState((cur) => (cur?.id === id ? null : cur)), 10000);
      }
      setOpenItem((cur) => (cur && cur.id === id ? updated : cur));
      openRef.current = openRef.current?.id === id ? updated : openRef.current;
      // Put the server's copy straight into every cached list, then reload only what
      // the edit can reshuffle. The full list reloads only when rows appear or move.
      updateCachedItem(id, updated);
      // A child can pause or resume without its own due date or revision changing.
      const parentStatusChanged = "status" in body && ["objective", "key_result", "initiative"].includes(updated.okr_level ?? "");
      if (parentStatusChanged || updated.spawned_id || updated.stopped_routines?.length || updated.resumed_routines
        || "recurrence_undo_token" in body || "closure_undo_token" in body || "restart_routine" in body || "parent_id" in body) await refresh();
      else await refreshToday();
      return updated;
    });
    patchChain.current = run.then(() => undefined).catch(() => undefined);
    return run;
  };

  const scheduleCheckInUndo = (
    id: string,
    title: string,
    previousStatus: Status,
    checkInId: string,
    expectedUpdatedAt: string,
    spawnedId?: string | null,
    spawnedDueOn?: string | null,
    finishedRoutine = false,
  ) => {
    if (undoTimerRef.current) window.clearTimeout(undoTimerRef.current);
    setUndoState({ id, title, previousStatus, checkInId, expectedUpdatedAt, spawnedId, spawnedDueOn, finishedRoutine });
    undoTimerRef.current = window.setTimeout(() => {
      setUndoState((cur) => (cur?.id === id ? null : cur));
    }, 5000);
  };

  const queueCheckIn = (id: string, payload: Omit<import("./api").CreateCheckInPayload, "idempotency_key">, revisionOverride?: string, levelOverride?: OkrLevel | null) => {
    if (!accountId || !offlineWorkspace) return false;
    if (payload.corrects_id) {
      flash(undefined, "اصلاح گزارش قبلی به اتصال نیاز دارد.", true);
      return false;
    }
    const current = openRef.current?.id === id ? openRef.current : todayItems.find((item) => item.id === id) || itemsRef.current.find((item) => item.id === id);
    if ((current?.okr_level ?? levelOverride) !== "task" || !(current?.updated_at || revisionOverride || payload.expected_updated_at)) return false;
    const row = queueOperation({
      kind: "checkin", target_id: id, local_ref: null, expected_revision: current?.updated_at || revisionOverride || payload.expected_updated_at,
      payload: {
        result: payload.result,
        ...(payload.routine_action ? { routine_action: payload.routine_action } : {}),
        ...(payload.actual_minutes == null ? {} : { actual_minutes: payload.actual_minutes, duration_source: payload.duration_source || "user_reported" }),
        friction: payload.friction || "",
      },
    });
    if (!row) return false;
    if (payload.result === "done") updateCachedItem(id, { status: "done", ...(payload.routine_action === "finish" ? { recurrence: "none", remind_time: null } : {}) });
    if (payload.result === "partly") updateCachedItem(id, { status: "in_progress" });
    flash(undefined, "گزارش اجرا روی دستگاه ثبت شد و منتظر همگام‌سازی است.");
    return true;
  };

  const queuePrimaryFocus = (objectiveId: string | null, expectedAssignmentId: string | null) => {
    if (!accountId || !offlineWorkspace) return false;
    const existing = readOfflineOperations(accountId).find((row) => row.status === "pending" && row.kind === "primary_focus");
    const operationId = existing?.operation_id || crypto.randomUUID();
    const expected = existing ? (typeof existing.payload.expected_assignment_id === "string" ? existing.payload.expected_assignment_id : null) : (expectedAssignmentId?.startsWith("local:") ? null : expectedAssignmentId);
    try {
      if (existing) updateOfflineOperation(accountId, existing.operation_id, { payload: { objective_id: objectiveId, expected_assignment_id: expected } });
      else if (!queueOperation({
        operation_id: operationId, kind: "primary_focus", target_id: `primary-focus:${offlineWorkspace}`, local_ref: `local:${operationId}`,
        payload: { objective_id: objectiveId, expected_assignment_id: expected }, expected_revision: expected,
      })) return false;
    } catch { return false; }
    const target = [...items, ...todayItems, ...(cachedToday?.objectives || [])].find((item) => item.id === objectiveId);
    const current = qc.getQueryData<PrimaryFocusSnapshot>(["primary-focus"]) || cachedToday?.primary_focus || { active: null, history: [] };
    const active = objectiveId && target ? {
      id: `local:${operationId}`,
      objective: { id: target.id, title: target.title, status: target.status, eligible: true },
      source: "user" as const,
      started_at: new Date().toISOString(),
      ended_at: null,
    } : null;
    const optimistic = { ...current, active };
    qc.setQueryData(["primary-focus"], optimistic);
    if (todayQ.data) saveCachedToday(accountId, todayQ.data, { primary_focus: optimistic, weekly_planning: planningMode }, false);
    syncOfflineQueueState();
    return true;
  };

  const queueCommitmentStart = (task: import("./api").PlanningTask, day: string, expectedCommitmentId: string | null) => {
    if (!accountId || !offlineWorkspace) return false;
    const existing = readOfflineOperations(accountId).find((row) => row.status === "pending" && row.kind === "commitment" && row.payload.date === day);
    const operationId = existing?.operation_id || crypto.randomUUID();
    const expected = existing ? (typeof existing.payload.expected_commitment_id === "string" ? existing.payload.expected_commitment_id : null) : (expectedCommitmentId?.startsWith("local:") ? null : expectedCommitmentId);
    try {
      if (existing) updateOfflineOperation(accountId, existing.operation_id, { target_id: task.id, payload: { ...existing.payload, action: "start", date: day, expected_commitment_id: expected } });
      else if (!queueOperation({
        operation_id: operationId, kind: "commitment", target_id: task.id, local_ref: `local:${operationId}`,
        payload: { action: "start", date: day, expected_commitment_id: expected }, expected_revision: expected,
      })) return false;
    } catch { return false; }
    const old = qc.getQueryData<import("./api").PlanningTodaySnapshot>(["planning-today", day]) || cachedToday?.planning_today;
    if (old?.must_win.task?.id === task.id) {
      const provisional = {
        id: `local:${operationId}`, date: day, task, primary_focus_assignment_id: old.primary_focus?.id ?? null,
        status: "active" as const, source: "daily_recommendation" as const, rescheduled_from_id: null,
        rescheduled_to_id: null, planned_at: new Date().toISOString(), completed_at: null,
      };
      const next = { ...old, must_win: { ...old.must_win, kind: "commitment" as const, commitment: provisional } };
      qc.setQueryData(["planning-today", day], next);
      if (todayQ.data) saveCachedToday(accountId, todayQ.data, { planning_today: next, weekly_planning: true }, false);
    }
    syncOfflineQueueState();
    return true;
  };

  const markDone = async (id: string, fallback?: { updated_at: string; okr_level: OkrLevel | null; title?: string; status?: Status }) => {
    const found = todayItems.find((i) => i.id === id) || items.find((i) => i.id === id);
    if (found?.completion_available_on && found.completion_available_on > gregorianToday) {
      setOpenItem(found);
      return;
    }
    const level = found?.okr_level ?? fallback?.okr_level;
    const revision = found?.updated_at || fallback?.updated_at;
    if (undoTimerRef.current) window.clearTimeout(undoTimerRef.current);
    if (level === "task") {
      if (offline) {
        if (revision) queueCheckIn(id, { result: "done", expected_updated_at: revision, actual_minutes: null, duration_source: null, friction: "" }, revision, level);
        return;
      }
      if (!revision) {
        flash(undefined, "نسخهٔ تازهٔ این کار بارگذاری نشده است.", true);
        return;
      }
      await api.createCheckIn({
        task_id: id,
        result: "done",
        expected_updated_at: revision,
        idempotency_key: crypto.randomUUID(),
      }).then(async (result) => {
        scheduleCheckInUndo(
          id,
          found?.title || fallback?.title || "کار",
          found?.status || fallback?.status || "not_started",
          result.record.id,
          result.task.updated_at,
          result.spawned_id,
          result.spawned_due_on,
        );
        updateCachedItem(id, { status: result.task.status, updated_at: result.task.updated_at });
        if (result.spawned_id) await refresh();
        else await refreshToday();
      }).catch((error: unknown) => {
        flash(undefined, error instanceof Error ? error.message : "گزارش اجرا ثبت نشد.", true);
      });
      return;
    }
    try {
      const updated = await patch(id, { status: "done" }, revision, level);
      if (offline || !updated) return;
      setUndoState({
        id, title: found?.title || fallback?.title || "کار",
        previousStatus: found?.status || fallback?.status || "not_started",
        expectedUpdatedAt: updated.updated_at, spawnedId: updated.spawned_id,
        spawnedDueOn: updated.spawned_due_on,
        recurrenceUndoToken: updated.recurrence_undo_token,
        closureUndoToken: updated.closure_undo_token,
        stoppedCount: updated.stopped_routines?.length ?? 0,
      });
      undoTimerRef.current = window.setTimeout(() => {
        setUndoState((cur) => (cur?.id === id ? null : cur));
      }, updated.closure_undo_token ? 10000 : 5000);
    } catch (error) {
      flash(undefined, error instanceof Error ? error.message : "کار انجام‌شده ثبت نشد.", true);
    }
  };

  const undoDone = () => {
    if (!undoState) return;
    if (undoTimerRef.current) window.clearTimeout(undoTimerRef.current);
    const { id, previousStatus, expectedUpdatedAt, recurrenceUndoToken, closureUndoToken } = undoState;
    setUndoState(null);
    if (undoState.checkInId && undoState.expectedUpdatedAt) {
      void api.undoCheckIn(undoState.checkInId, {
        expected_updated_at: undoState.expectedUpdatedAt,
        idempotency_key: crypto.randomUUID(),
      }).then(() => refresh()).catch((error: unknown) => {
        flash(undefined, error instanceof Error ? error.message : "لغو گزارش انجام نشد.", true);
      });
      return;
    }
    void patch(id, {
      status: previousStatus,
      ...(recurrenceUndoToken ? { recurrence_undo_token: recurrenceUndoToken } : {}),
      ...(closureUndoToken ? { closure_undo_token: closureUndoToken } : {}),
    }, expectedUpdatedAt).catch((error: unknown) => {
      flash(undefined, error instanceof Error ? error.message : "لغو انجام نشد.", true);
    });
  };

  const deferItem = (id: string, fallback?: { updated_at: string; okr_level: OkrLevel | null }) => {
    if (!gregorianToday) return;
    void patch(id, { defer_on: addDaysIso(gregorianToday, 1) }, fallback?.updated_at, fallback?.okr_level);
    flash(undefined, "به فردا موکول شد");
  };

  const deferMany = (rows: WorkItem[]) => {
    if (!gregorianToday || rows.length === 0) return;
    const tomorrow = addDaysIso(gregorianToday, 1);
    rows.forEach((row) => void patch(row.id, { defer_on: tomorrow }, row.updated_at, row.okr_level));
    flash(undefined, `${rows.length.toLocaleString("fa-IR")} کار به فردا رفت`);
  };

  const moveTodayRow = (id: string, delta: number, orderedRows: Array<{ id: string; updated_at: string; user_pin_rank: number | null }>) => {
    const from = orderedRows.findIndex((row) => row.id === id);
    const to = from + delta;
    if (from < 0 || to < 0 || to >= orderedRows.length) return;
    const next = [...orderedRows];
    [next[from], next[to]] = [next[to], next[from]];
    const nextIds = next.map((row) => row.id);
    const todaySnapshot = qc.getQueryData<{ items: WorkItem[]; empty_copy: string; cta_tree: string; cta_inbox: string; jalali_today: string; today: string }>(["today", accountId]);
    if (todaySnapshot) {
      const selected = new Set(nextIds);
      const rank = new Map(nextIds.map((rowId, index) => [rowId, index * 10]));
      const inOrder = [...todaySnapshot.items].sort((a, b) => (rank.get(a.id) ?? Number.MAX_SAFE_INTEGER) - (rank.get(b.id) ?? Number.MAX_SAFE_INTEGER));
      qc.setQueryData(["today", accountId], { ...todaySnapshot, items: inOrder.map((row) => selected.has(row.id) ? { ...row, user_pin_rank: rank.get(row.id) ?? row.user_pin_rank } : row) });
    }
    const plan = qc.getQueryData<import("./api").PlanningTodaySnapshot>(["planning-today", gregorianToday]);
    if (plan) {
      const selected = new Set(nextIds);
      const rank = new Map(nextIds.map((rowId, index) => [rowId, index * 10]));
      const reorder = (rows: import("./api").PlanningTask[]) => {
        const picked = rows.filter((row) => selected.has(row.id));
        if (picked.length !== nextIds.length) return rows.map((row) => selected.has(row.id) ? { ...row, user_pin_rank: rank.get(row.id) ?? row.user_pin_rank } : row);
        const byId = new Map(rows.map((row) => [row.id, row]));
        return nextIds.map((rowId) => ({ ...byId.get(rowId)!, user_pin_rank: rank.get(rowId) ?? null }));
      };
      const nextPlan = { ...plan, must_do: reorder(plan.must_do), other: reorder(plan.other) };
      qc.setQueryData(["planning-today", gregorianToday], nextPlan);
      if (accountId && todaySnapshot) saveCachedToday(accountId, todaySnapshot, { planning_today: nextPlan }, false);
    }
    const rank = new Map(nextIds.map((rowId, index) => [rowId, index * 10]));
    void (async () => {
      try {
        for (const row of next) {
          const nextRank = rank.get(row.id)!;
          if (row.user_pin_rank === nextRank) continue;
          await patch(row.id, { user_pin_rank: nextRank }, row.updated_at);
        }
        if (!offline) flash(undefined, "ترتیب امروز ذخیره شد.");
      } catch (error) {
        flash(undefined, error instanceof Error ? error.message : "ترتیب ذخیره نشد.", true);
      }
    })();
  };

  const discardOperation = (operationId: string) => {
    if (!accountId) return;
    discardOfflineOperation(accountId, operationId);
    syncOfflineQueueState();
  };

  const retryOperation = (operationId: string) => {
    if (!accountId) return;
    updateOfflineOperation(accountId, operationId, { status: "pending", error_code: undefined, error_message: undefined });
    syncOfflineQueueState();
    replayFailures.current = 0;
    setReplayWake((wake) => wake + 1);
  };

  const refreshAndReapply = async (row: OfflineOperation) => {
    if (!accountId) return;
    try {
      if (row.kind === "capture") {
        // A fresh operation key is required if the original capture Draft expired.
        queueOperation({
          kind: "capture", target_id: null, local_ref: `local:${crypto.randomUUID()}`,
          payload: { ...row.payload, draft_id: undefined, accepted: undefined, resolve_decision: undefined }, expected_revision: null,
        });
        flash(undefined, "نسخهٔ تازه‌ای از ثبت در صف همگام‌سازی قرار گرفت.");
        return;
      }
      if (row.kind === "patch" || row.kind === "checkin") {
        const latest = (await api.items()).find((item) => item.id === row.target_id);
        if (!latest) throw new Error("این کارت روی سرور پیدا نشد.");
        updateOfflineOperation(accountId, row.operation_id, {
          status: "pending", expected_revision: latest.updated_at,
          ...(row.kind === "checkin" ? { payload: { ...row.payload, expected_updated_at: latest.updated_at } } : {}),
          error_code: undefined, error_message: undefined,
        });
      } else if (row.kind === "primary_focus") {
        const latest = await api.primaryFocus();
        updateOfflineOperation(accountId, row.operation_id, {
          status: "pending", expected_revision: latest.active?.id ?? null,
          payload: { ...row.payload, expected_assignment_id: latest.active?.id ?? null },
          error_code: undefined, error_message: undefined,
        });
      } else if (row.kind === "commitment") {
        const latest = await api.planningToday(String(row.payload.date));
        updateOfflineOperation(accountId, row.operation_id, {
          status: "pending", expected_revision: latest.must_win.commitment?.id ?? null,
          payload: { ...row.payload, expected_commitment_id: latest.must_win.commitment?.id ?? null },
          error_code: undefined, error_message: undefined,
        });
      }
      syncOfflineQueueState();
      await refresh();
    } catch (error) {
      flash(undefined, error instanceof Error ? error.message : "تازه‌سازی انجام نشد.", true);
    }
  };

  const importLegacyCaptures = () => {
    if (!accountId || !offlineWorkspace) {
      flash(undefined, "پس از ورود آنلاین، حساب مقصد را مشخص کنید و دوباره تلاش کنید.", true);
      return;
    }
    for (const row of legacyCaptures) {
      const imported = queueOperation({
        operation_id: `legacy:${row.key}`, kind: "capture", target_id: null, local_ref: `local:legacy:${row.key}`,
        payload: { title: row.title, due_on: gregorianToday || null }, expected_revision: null,
      });
      if (!imported) return;
    }
    clearLegacyCaptures();
    setLegacyCaptures([]);
  };

  if (!sessionReady) {
    return (
      <>
        <UpdateNotice />
        <BootSkeleton />
      </>
    );
  }
  if (!authed || authPage) {
    return (
      <>
        <UpdateNotice />
        <Login onAuthed={() => {
          qc.clear();
          setOffline(false);
          setAuthed(true);
          if (authed) window.location.reload();
        }} />
      </>
    );
  }
  const openAssistant = (prompt = "", mode: "auto" | "assistant" | "interview" = "auto") => {
    setAssistantPrompt(prompt);
    // «بعداً» defers onboarding. An item-specific request also needs the work tools immediately.
    setAssistantMode(mode === "auto" && (interviewCardHidden || prompt) ? "assistant" : mode);
    setCoachOpen(true);
  };
  const restoreDeleted = async (batchId: string) => {
    setDeletedToast(null);
    try {
      await api.restoreTrash(batchId);
      flash(undefined, "برگشت.");
      await refresh();
    } catch (error) {
      flash(undefined, error instanceof Error ? error.message : "برنگشت؛ از سطل زباله در تنظیمات امتحان کنید.", true);
    }
  };
  const rolloverToToday = async (ids: string[]) => {
    if (!gregorianToday) return;
    const rows = ids.map((id) => todayItems.find((item) => item.id === id)).filter((row): row is WorkItem => Boolean(row));
    const results = await Promise.allSettled(rows.map((row) => patch(row.id, { due_on: gregorianToday }, row.updated_at, row.okr_level)));
    const failed = results.filter((result) => result.status === "rejected").length;
    flash(undefined, failed ? `${new Intl.NumberFormat("fa-IR").format(failed)} کار منتقل نشد.` : "به امروز منتقل شد.", failed > 0);
    await refresh();
  };
  const interviewPending = personalInterviewAvailable && personalContextQ.data?.interview_done === false && !interviewCardHidden;
  const assistantCard = interviewPending ? (
    <div className="rounded-2xl border border-accent/30 bg-accent-soft/25 p-3">
      <p className="text-sm font-semibold text-ink">بیایید با هم آشنا شویم</p>
      <p className="mt-0.5 text-xs leading-5 text-ink-muted">حدود ده دقیقه دربارهٔ کارها و هدف‌هایتان صحبت می‌کنیم. خودتان انتخاب می‌کنید چه چیزهایی ذخیره شود.</p>
      <div className="mt-2 flex gap-2">
        <button type="button" onClick={() => openAssistant("", "interview")} className="min-h-11 rounded-xl bg-accent px-4 text-xs font-bold text-accent-ink">شروع گفتگو</button>
        <button type="button" onClick={() => { localStorage.setItem("wg_interview_later", "1"); setInterviewCardHidden(true); }} className="min-h-11 rounded-xl px-3 text-xs text-ink-secondary">بعداً</button>
      </div>
    </div>
  ) : null;
  const openHierarchy = (origin: WorkItem | null = null) => {
    hierarchyOrigin.current = origin;
    hierarchyFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setAttachChild(origin && !origin.parent_id && origin.okr_level !== "objective" ? origin : null);
    setOpenItem(null);
    setHierarchyOpen(true);
  };
  const closeHierarchy = () => {
    setHierarchyOpen(false);
    setAttachChild(null);
    setChosenParent(null);
    const origin = hierarchyOrigin.current;
    setOpenItem(origin ? { ...(items.find((item) => item.id === origin.id) || origin), parent_id: origin.parent_id } : null);
    if (!origin) requestAnimationFrame(() => hierarchyFocus.current?.focus());
  };
  const attachContext = attachChild ? `وصل کردن «${attachChild.title}»؛ ${OKR_LABEL[attachChild.okr_level || "task"]} را به والد مجاز وصل کنید.` : undefined;
  const legalChosenParent = openItem && attachChild && openItem.id !== attachChild.id
    && canAttach(attachChild.okr_level, openItem.okr_level)
    && !wouldCycle(new Map(items.map((item) => [item.id, item])), attachChild.id, openItem.id);

  const proposalFields = () => {
    if (!draft) return [];
    const p = draft.proposal;
    if (draft.kind === "attach") {
      const ops = (Array.isArray(p.ops) ? p.ops : []) as Record<string, unknown>[];
      const temps: Record<string, string> = {};
      const rows: { label: string; value: string }[] = [];
      for (const op of ops) {
        if (op.op === "create") {
          const level = OKR_LABEL[op.okr_level as OkrLevel] || String(op.okr_level || "");
          const title = String(op.title || "");
          temps[String(op.temp_id || "")] = title;
          rows.push({ label: `ساختن ${level}`, value: title });
        } else if (op.op === "reparent") {
          const child = items.find((i) => i.id === op.item_id);
          const parentId = String(op.parent_id || "");
          const parentTitle = temps[parentId] || items.find((i) => i.id === parentId)?.title || parentId;
          rows.push({ label: "وصل", value: `${child?.title || "کارت"} ← ${parentTitle}` });
        }
      }
      return rows;
    }
    const rows = [
      { label: "عنوان", value: String(p.title || p.suggested_title || p.content || "") },
      { label: "نوع", value: p.okr_level ? OKR_LABEL[p.okr_level as keyof typeof OKR_LABEL] : p.action === "memory" ? "حافظه" : "وظیفه" },
    ];
    if (p.theme) rows.push({ label: "تم", value: String(p.theme) });
    if (p.priority) {
      rows.push({
        label: "اولویت",
        value: PRIORITY_LABEL[p.priority as keyof typeof PRIORITY_LABEL] || String(p.priority),
      });
    }
    if (p.importance === 1 || p.importance === 3) {
      rows.push({ label: "اهمیت", value: p.importance === 3 ? "زیاد" : "کم" });
    }
    if (p.urgency === 1 || p.urgency === 3) {
      rows.push({ label: "فوریت", value: p.urgency === 3 ? "زیاد" : "کم" });
    }
    if (p.due_on) rows.push({ label: "سررسید", value: prettyIso(String(p.due_on)) });
    return rows;
  };

  const notificationState = {
    permission: notificationStatus(),
    web_push_capable: pushSupported(),
    server_ready: pushStatus?.server_ready === true,
    device_subscribed: pushStatus?.subscribed === true,
    foreground_fallback: pushStatus?.capabilities?.foreground_fallback !== false,
    morning_digest_enabled: pushStatus?.morning_digest_enabled === true,
    night_summary_enabled: pushStatus?.night_summary_enabled === true,
    release_update_enabled: pushStatus?.subscribed === true && pushStatus?.release_push_enabled === true && pushStatus?.capabilities?.release_updates === true,
    last_test_result: lastTestResult,
    last_delivery: pushStatus?.last_delivery ?? null,
  } as const;

  return (
    <div dir="rtl" className="h-dvh w-full overflow-x-hidden bg-canvas text-ink">
      <UpdateNotice />
      <div className="h-full w-full max-w-[480px] mx-auto flex flex-col overflow-hidden bg-canvas sm:border-x sm:border-border">
        <a href="#main-content" className="sr-only focus:not-sr-only focus:absolute focus:z-50 focus:rounded-lg focus:bg-surface focus:px-4 focus:py-3 focus:text-ink">
          رفتن به محتوای اصلی
        </a>
        <header className="min-h-14 bg-surface border-b border-border flex items-center justify-between px-4 pt-[env(safe-area-inset-top)] shrink-0 min-w-0 shadow-xs">
          <div className="flex items-center min-w-0">
            <h1 className="sr-only">{APP_NAME}</h1>
            {/* The brand opens Settings, as the old «M» did: wordmark where it fits, the symbol alone when narrow. */}
            <button
              type="button"
              onClick={() => setSettingsOpen(true)}
              className="wg-brand-plate min-h-11 min-w-11 shrink-0 rounded-xl flex items-center justify-center px-1.5 -ms-1.5 hover:bg-surface-subtle focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus"
              aria-label="تنظیمات"
            >
              <LogoMark height={30} alt="" className="min-[360px]:hidden" />
              <Logo height={22} alt="" className="hidden min-[360px]:block" />
            </button>
          </div>
          <div className="flex items-center gap-1 shrink-0">
            <ThemeToggle />
              <button
              type="button"
              onClick={() => openAssistant()}
              className="flex items-center justify-center gap-1.5 min-h-11 min-w-11 px-2 min-[400px]:px-3.5 rounded-full bg-accent text-accent-ink hover:bg-accent-hover font-semibold text-xs shadow-xs transition-colors"
              aria-label="دستیار"
            >
              <Sparkles className="w-4 h-4 stroke-[2.5]" />
              <span>دستیار</span>
            </button>
            <button
              type="button"
              onClick={() => setLogoutConfirm(true)}
              className="min-h-11 min-w-11 flex items-center justify-center text-ink-muted hover:text-ink transition-colors"
              aria-label="خروج"
            >
              <LogOut className="w-5 h-5" />
            </button>
          </div>
        </header>
        <InstallBanner />
        {!offline && failedReads.length > 0 && (
          <div role="status" className="flex items-center justify-between gap-2 bg-warning-soft px-4 py-1 text-warning text-xs font-bold">
            <span>{todayQ.isError && !todayQ.data
              ? "کارهای امروز دریافت نشد."
              : "بعضی اطلاعات به‌روز نشد. ممکن است اطلاعات قبلی را ببینید."}</span>
            <button type="button" className="min-h-11 shrink-0 underline disabled:opacity-50"
              disabled={failedReads.some((query) => query.isFetching)}
              onClick={() => failedReads.forEach((query) => void query.refetch())}>تلاش دوباره</button>
          </div>
        )}
        {offline && (
          <div className="bg-warning-soft border-b border-warning/50 px-4 py-2 text-center text-warning text-xs font-bold">
            آفلاین هستید. کارها روی دستگاه می‌مانند.
            {navigator.onLine && <button type="button" className="ms-2 min-h-11 underline" onClick={() => setSessionAttempt((attempt) => attempt + 1)}>تلاش دوباره برای اتصال</button>}
          </div>
        )}
        {(pushAsk || pushDenied) && !hidePushPrompt && (
          <div className="flex items-center gap-1 border-b border-border bg-accent-soft px-3 text-accent">
            <button type="button" onClick={() => pushDenied ? setPermissionHelpOpen(true) : void askNotifications("test")}
              className="flex min-h-11 flex-1 items-center gap-2 text-start text-xs font-semibold">
              {pushDenied ? <BellOff size={16} aria-hidden /> : <Bell size={16} aria-hidden />}
              {pushDenied ? "راهنمای روشن کردن اعلان‌های گوشی" : "فعال کردن یادآوری روی گوشی"}
            </button>
            <button type="button" aria-label="فعلاً نه" onClick={() => {
              setHidePushPrompt(true);
              try { sessionStorage.setItem("wg.hidePushPrompt", "1"); } catch { /* session only */ }
            }} className="grid min-h-11 min-w-11 place-items-center rounded-xl hover:bg-surface">
              <X size={16} aria-hidden />
            </button>
          </div>
        )}
        {permissionHelpOpen && (
          <Suspense fallback={null}>
            <NotificationPermissionHelp
              open
              onClose={() => setPermissionHelpOpen(false)}
              onGranted={() => {
                setPermissionHelpOpen(false);
                void askNotifications("ask");
              }}
            />
          </Suspense>
        )}
        {errorBanner && (
          <div
            className={cn(
              "px-4 py-2 text-center text-xs font-bold",
              bannerErr ? "bg-danger-soft text-danger" : "bg-success-soft text-success"
            )}
            onClick={() => setErrorBanner("")}
          >
            {errorBanner}
          </div>
        )}

        <main id="main-content" tabIndex={-1} className="flex-1 overflow-hidden relative flex flex-col min-w-0">
          {tab === "today" && !todayQ.data && todayQ.isPending && !offline && <TodaySkeleton />}
          {tab === "today" && (todayQ.data || todayQ.isSuccess || offline) && (
            <TodayView
              reminders={reminders}
              allItems={items}
              onHierarchy={() => setTab("tree")}
              items={todayItems}
              emptyCopy={emptyCopy}
              jalaliToday={jalaliToday}
              todayIso={gregorianToday}
              assistantAction={assistantCard}
              highlightId={highlightId}
              offlineQueue={(
                <OfflineQueuePanel
                  operations={offlineOperations}
                  legacyCaptures={legacyCaptures}
                  offline={offline}
                  hasAccount={Boolean(accountId && offlineWorkspace)}
                  itemTitle={(id) => todayItems.find((item) => item.id === id)?.title || items.find((item) => item.id === id)?.title || "کارت"}
                  onRetry={retryOperation}
                  onReapply={(row) => void refreshAndReapply(row)}
                  onDiscard={discardOperation}
                  onImportLegacy={importLegacyCaptures}
                  onDiscardLegacy={() => { clearLegacyCaptures(); setLegacyCaptures([]); }}
                />
              )}
              planningMode={planningMode}
              planning={planningMode ? (
                <Suspense fallback={null}><TodayPlanning
                  data={planningTodayQ.data}
                  loading={planningTodayQ.isPending}
                  failed={planningTodayQ.isError}
                  offline={offline}
                  confirmedSchedulingEnabled={
                    featuresQ.data?.features?.confirmed_scheduling === true
                    && featuresQ.data?.features?.weekly_planning === true
                    && featuresQ.data?.features?.calendar_sync === true
                    && featuresQ.data?.features?.calendar_mirroring === true
                  }
                  onRetry={() => void planningTodayQ.refetch()}
                  onOpenTask={(id) => {
                    const cached = todayItems.find((item) => item.id === id) || items.find((item) => item.id === id);
                    if (cached) {
                      setOpenItem(cached);
                      return;
                    }
                    const task = [
                      planningTodayQ.data?.must_win?.task,
                      ...(planningTodayQ.data?.must_do || []),
                      ...(planningTodayQ.data?.other || []),
                    ].find((item) => item?.id === id);
                    if (task) setOpenItem(planningTaskAsWorkItem(task));
                  }}
                  onDone={(task) => markDone(task.id, task)}
                  onDefer={(task) => deferItem(task.id, task)}
                  onQueueCommitment={queueCommitmentStart}
                  onMove={(_task, delta, ordered) => moveTodayRow(_task.id, delta, ordered)}
                  onGoTree={() => setTab("tree")}
                /></Suspense>
              ) : null}
              onDone={markDone}
              onOpen={setOpenItem}
              onDefer={deferItem}
              onRollover={(ids) => void rolloverToToday(ids)}
              onArchive={() => setArchiveOpen(true)}
              onGoCalendar={() => {
                setCalendarVisited(true);
                setTab("calendar");
                if (gregorianToday) pickCalendarDay(gregorianToday, jalaliToday);
              }}
              onWeeklyReview={planningMode ? () => setWeeklyReviewOpen(true) : undefined}
              summary={todaySummary}
              onOpenDoneToday={() => {
                setCalendarMode("done");
                setCalendarVisited(true);
                setTab("calendar");
                if (gregorianToday) pickCalendarDay(gregorianToday, jalaliToday);
              }}
            />
          )}
          {tab === "tree" && (
            <Suspense fallback={<div role="status" className="grid flex-1 place-items-center text-sm text-ink-muted">در حال بارگذاری…</div>}><TreeView
              items={items}
              onOpen={setOpenItem}
              onMetric={(id, n) => api.setCurrent(id, { metric_current: n }).then(() => refresh())}
              onCreate={createInTree}
              onReparent={reparentInTree}
              onProposeAttach={(childId, parentId) => proposeAttach(childId, parentId)}
              proposing={attachBusy}
              routines={statsQ.data?.routines ?? []}
            /></Suspense>
          )}
          {(tab === "calendar" || calendarVisited) && (
            <div className={tab === "calendar" ? "flex min-h-0 flex-1 flex-col" : "hidden"}>
            <Suspense fallback={<div role="status" className="grid flex-1 place-items-center text-sm text-ink-muted">در حال بارگذاری…</div>}><CalendarView
              todayIso={gregorianToday}
              reminders={reminders}
              items={items}
              reloadKey={`${me?.timezone || ""}:${items.map((i) => `${i.id}:${i.due_on}:${i.remind_time}:${i.snoozed_until ?? ""}:${i.status}`).join("|")}`}
              onOpen={setOpenItem}
              onComplete={(item) => markDone(item.id, item)}
              onSelectDay={pickCalendarDay}
              onComposeDay={(g, pretty) => { pickCalendarDay(g, pretty); setCaptureFocus((n) => n + 1); }}
              onSelectTime={setPendingRemindTime}
              remindTime={pendingRemindTime}
              onGoToday={() => {
                setPendingDue(null);
                setPendingDueLabel(null);
                setPendingRemindTime(null);
                setTab("today");
              }}
              mode={calendarMode}
              onModeChange={setCalendarMode}
            /></Suspense>
            </div>
          )}
          {undoState && (
            <ToastUndo
              undo={{
                id: undoState.id,
                label: undoState.stoppedCount
                  ? `ابتکار عمل انجام شد و تکرار ${new Intl.NumberFormat("fa-IR").format(undoState.stoppedCount)} وظیفه پایان یافت`
                  : `«${undoState.title}» انجام شد`,
                item_id: undoState.id,
                previous_status: undoState.previousStatus,
                spawned_next_id: undoState.spawnedId,
                detail: undoState.finishedRoutine ? "تکرار و یادآوری پایان یافت" : undoState.stoppedCount ? `«${undoState.title}»` : nextOccurrenceCopy(undoState.spawnedDueOn, gregorianToday),
              }}
              onUndo={undoDone}
              onDismiss={() => setUndoState(null)}
            />
          )}
        </main>

        {hierarchyOpen && <ContextSheet title="سلسله مراتب" onBack={closeHierarchy} covered={Boolean(openItem)}>
          {attachContext && <p className="mx-4 mt-3 rounded-xl border border-warning/50 p-3 text-sm text-warning">{attachContext}</p>}
          <Suspense fallback={<div role="status" className="grid flex-1 place-items-center text-sm text-ink-muted">در حال بارگذاری…</div>}><TreeView items={items} onOpen={setOpenItem} onMetric={(id, n) => api.setCurrent(id, { metric_current: n }).then(() => refresh())} onCreate={createInTree} onReparent={reparentInTree} onProposeAttach={(childId, parentId) => proposeAttach(childId, parentId)} proposing={attachBusy} /></Suspense>
        </ContextSheet>}
        {helpOpen && <ContextSheet title="راهنما" onBack={() => setHelpOpen(false)}>
          <div className="space-y-4 p-4 text-sm leading-7 text-ink-secondary">
            <p><b className="text-ink">کار تازه:</b> پایین صفحه بنویسید و «افزودن» را بزنید. «فردا» یا «هفته بعد» را هم در متن بنویسید، تاریخ خودش تنظیم می‌شود.</p>
            <p><b className="text-ink">هدف‌ها:</b> در «سلسله مراتب» هدف ← نتیجهٔ کلیدی ← ابتکار عمل ← وظیفه را می‌سازید. کارت را نگه دارید و روی والد بکشید تا وصل شود.</p>
            <p><b className="text-ink">تقویم:</b> روی یک روز بزنید تا کار بعدی برای همان روز ثبت شود.</p>
            <p><b className="text-ink">دستیار:</b> با صدا یا متن بگویید چه می‌خواهید. هر چیزی که بسازد اول پیش‌نویس است و تا شما تأیید نکنید ذخیره نمی‌شود.</p>
            <p><b className="text-ink">حذف:</b> هر مورد با زیرمجموعه‌هایش ۳۰ روز در سطل زباله می‌ماند و از «تنظیمات › حساب» برمی‌گردد.</p>
          </div>
        </ContextSheet>}
        {chosenParent && attachChild && <CreamConfirm title="وصل به هدف" fields={[{ label: "کار", value: attachChild.title }, { label: "والد", value: chosenParent.title }]} onCancel={() => setChosenParent(null)} confirmLabel="تأیید" onConfirm={async () => {
          try {
            await api.patchItem(attachChild.id, { parent_id: chosenParent.id, updated_at: attachChild.updated_at });
            hierarchyOrigin.current = { ...attachChild, parent_id: chosenParent.id };
            await refresh();
            closeHierarchy();
          } catch (error) { flash(undefined, error instanceof Error ? error.message : "وصل نشد؛ دوباره تلاش کنید.", true); }
        }} />}
        {goalSuggestion && !goalSuggestionConfirm && (
          <div role="status" className="fixed inset-x-3 bottom-20 z-30 mx-auto flex max-w-[456px] items-center gap-3 rounded-2xl border border-warning/60 bg-accent-soft px-4 py-3 shadow-xl" dir="rtl">
            <div className="min-w-0 flex-1">
              <p className="text-sm font-bold text-warning">یک مسیر هدف برای «{goalSuggestion.item.title}» پیدا شد</p>
              <p className="mt-1 truncate text-xs text-warning">{items.find((item) => item.id === goalSuggestion.receipt.parent_id)?.title || "دیدن پیشنهاد اتصال"}</p>
            </div>
            <button type="button" className="min-h-11 shrink-0 rounded-xl bg-accent px-3 text-xs font-bold text-accent-ink" onClick={openGoalSuggestion}>بررسی پیشنهاد</button>
            <button type="button" className="min-h-11 shrink-0 rounded-xl px-2 text-xs text-ink-secondary" onClick={() => void rejectGoalSuggestion()}>رد</button>
          </div>
        )}
        {goalSuggestion && goalSuggestionConfirm && <CreamConfirm
          key={goalSuggestion.receipt.draft_id}
          decision={goalSuggestion.receipt.decision}
          title="پیشنهاد اتصال به هدف"
          reasoning={goalSuggestion.receipt.reason || "این مسیر از روی متن کار پیشنهاد شده است."}
          fields={[
            { label: "کار", value: goalSuggestion.item.title },
            { label: "والد", value: items.find((item) => item.id === goalSuggestion.receipt.parent_id)?.title || "ابتکار عمل پیشنهادی" },
          ]}
          onCancel={() => setGoalSuggestionConfirm(false)}
          onReject={() => void rejectGoalSuggestion()}
          onConfirm={(resolveDecision) => void applyGoalSuggestion(resolveDecision)}
          confirmLabel="وصل شود"
        />}
        {draft && (
          <CreamConfirm
            key={draft.id}
            decision={draft.decision}
            unrepairable={draft.kind === "attach" && Boolean(draft.decision?.code_blocked) && (!Array.isArray(draft.proposal.ops) || draft.proposal.ops.length === 0)}
            title={draft.kind === "coach" ? "پیشنهاد مربی" : draft.kind === "attach" ? "پیشنهاد ساختار" : "تأیید کارت"}
            reasoning={String(draft.proposal.reasoning || draft.proposal.reason || "")}
            fields={proposalFields()}
            extras={
              draft.proposal.okr_level === "key_result" ? (
                <div className="grid grid-cols-2 gap-2 text-xs">
                  <label>
                    هدف عددی
                    <input
                      type="number"
                      className="mt-1 w-full bg-surface border border-border-strong rounded-lg p-2"
                      defaultValue={String(draft.proposal.metric_target ?? "")}
                      onChange={(e) => {
                        draft.proposal.metric_target = e.target.value ? Number(e.target.value) : null;
                      }}
                    />
                  </label>
                  <label>
                    واحد
                    <input
                      className="mt-1 w-full bg-surface border border-border-strong rounded-lg p-2"
                      defaultValue={String(draft.proposal.metric_unit ?? "")}
                      placeholder="نفر، ٪"
                      onChange={(e) => {
                        draft.proposal.metric_unit = e.target.value;
                      }}
                    />
                  </label>
                </div>
              ) : null
            }
            onCancel={() => setDraft(null)}
            onReject={draft.kind === "attach" ? () => void rejectAttach() : undefined}
            rejectLabel={draft.kind === "attach" && draft.decision?.code_blocked ? "رد و تلاش دوباره" : undefined}
            onConfirm={applyDraft}
            confirmLabel={draft.kind === "attach" ? "تأیید" : "ثبت"}
          />
        )}
        {openItem && (
          <ItemSheet
            key={openItem.id}
            routineChildren={openItem.okr_level === "initiative"
              ? items.filter((row) => row.parent_id === openItem.id && (row.recurrence === "daily" || row.recurrence === "weekly")
                && (row.status === "not_started" || row.status === "in_progress")).length
              : 0}
            parentTitle={openItem.parent_id ? (items.find((row) => row.id === openItem.parent_id)?.title ?? openItem.parent_title ?? undefined) : undefined}
            onHierarchy={!hierarchyOpen ? () => openHierarchy(openItem) : undefined}
            onAssistant={!attachChild ? (prompt) => { setOpenItem(null); openAssistant(prompt); } : undefined}
            attachContext={hierarchyOpen ? attachContext : undefined}
            onSelectParent={legalChosenParent ? () => setChosenParent(openItem) : undefined}
            backLabel={hierarchyOpen ? "بازگشت" : "بستن"}
            item={openItem}
            todayIso={gregorianToday}
            offline={offline}
            onClose={() => setOpenItem(null)}
            onPatch={patch}
            onCheckIn={async (id, payload) => {
              if (offline) {
                return queueCheckIn(id, payload) ? { pending: true as const } : Promise.reject(new Error("گزارش اجرا روی دستگاه ذخیره نشد."));
              }
              const generation = sessionGeneration();
              await patchChain.current;
              assertSessionCurrent(generation);
              const revision = openRef.current?.id === id ? openRef.current.updated_at : payload.expected_updated_at;
              const result = await api.createCheckIn({ ...payload, expected_updated_at: revision, task_id: id, idempotency_key: crypto.randomUUID() });
              assertSessionCurrent(generation);
              const current = openRef.current?.id === id ? openRef.current : itemsRef.current.find((item) => item.id === id);
              if (payload.result === "done" && current) {
                scheduleCheckInUndo(id, current.title, current.status, result.record.id, result.task.updated_at, result.spawned_id, result.spawned_due_on, payload.routine_action === "finish");
                setOpenItem((value) => value?.id === id ? null : value);
              }
              if (current) {
                const updated = { ...current, status: result.task.status, updated_at: result.task.updated_at };
                setOpenItem((value) => (value?.id === id ? updated : value));
                if (openRef.current?.id === id) openRef.current = updated;
              }
              await refresh();
              return result;
            }}
            onMetric={(id, n) => api.setCurrent(id, { metric_current: n }).then(() => refresh())}
            onDelete={async (id, mode) => {
              const title = openItem.title;
              const result = await api.deleteItem(id, mode);
              setOpenItem(null);
              setDeletedToast({ batchId: result.batch_id, label: result.deleted > 1 ? `«${title}» و ${new Intl.NumberFormat("fa-IR").format(result.deleted - 1)} زیرمجموعه‌اش حذف شد` : `«${title}» حذف شد` });
              await refresh();
            }}
          />
        )}
        {weeklyReviewOpen && <Suspense fallback={null}><WeeklyReviewSheet
          open={weeklyReviewOpen}
          offline={offline}
          onClose={() => setWeeklyReviewOpen(false)}
          onSaved={() => void refresh()}
          week={statsQ.data?.week ?? null}
          weekFailed={statsQ.isError}
          items={items}
          onOpenItem={(item) => { setWeeklyReviewOpen(false); setOpenItem(item); }}
        /></Suspense>}
        {archiveOpen && (
          <Suspense fallback={null}><ArchiveSheet
            items={items}
            onClose={() => setArchiveOpen(false)}
            onOpen={(item) => {
              setArchiveOpen(false);
              setOpenItem(item);
            }}
          /></Suspense>
        )}
        {logoutConfirm && (
          <CreamConfirm
            title="خروج"
            subtitle="از حساب خارج شوید؟"
            fields={[]}
            onCancel={() => setLogoutConfirm(false)}
            onConfirm={async () => {
              await disablePushBeforeLogout();
              try {
                await api.logout("this");
              } catch {
                /* still leave */
              }
              setLogoutConfirm(false);
              signOut();
            }}
            confirmLabel="خروج"
          />
        )}
        {settingsOpen && (
          <Suspense fallback={null}><AccountSettings
            onCoach={() => { setSettingsOpen(false); openAssistant(); }}
            onInterview={personalInterviewAvailable ? () => { setSettingsOpen(false); openAssistant("", "interview"); } : undefined}
            onPersonalContext={() => { setSettingsOpen(false); setPersonalContextOpen(true); }}
            onTrashRestored={() => void refresh()}
            onHelp={() => { setSettingsOpen(false); setHelpOpen(true); }}
            me={me}
            quiet={quiet}
            onQuiet={setQuiet}
            morning={morning}
            onMorning={setMorning}
            onClose={() => setSettingsOpen(false)}
            onMe={(next) => {
              qc.setQueryData(["me", accountId], next);
              void qc.invalidateQueries({ queryKey: ["today"] });
              void qc.invalidateQueries({ queryKey: ["planning-today"] });
              void qc.invalidateQueries({ queryKey: ["items"] });
            }}
            onOpenAdmin={() => {
              setSettingsOpen(false);
              setAdminOpen(true);
            }}
            onLogout={signOut}
            onBeforeLogout={disablePushBeforeLogout}
            onRequestLogout={() => {
              setSettingsOpen(false);
              setLogoutConfirm(true);
            }}
            onAskNotifications={() => void askNotifications(notificationStatus() === "granted" ? "test" : "ask")}
            onDisableScheduledPush={() => void disableScheduledPush()}
            scheduledPushAvailable={pushStatus?.available === true && pushSupported()}
            scheduledPushSubscribed={pushStatus?.subscribed === true}
            pushStatus={pushStatus}
            notificationState={notificationState}
            lastTestResult={lastTestResult}
            notifStatus={notificationStatus()}
            calendarSyncEnabled={featuresQ.data?.features?.calendar_sync === true}
            calendarMirroringEnabled={featuresQ.data?.features?.calendar_mirroring === true}
          /></Suspense>
        )}
        {adminOpen && <Suspense fallback={null}><AdminUsage onClose={() => setAdminOpen(false)} /></Suspense>}
        {personalContextOpen && <Suspense fallback={null}><PersonalContextPanel
          open={personalContextOpen}
          offline={offline}
          onClose={() => { setPersonalContextOpen(false); void personalContextQ.refetch(); }}
          onStartInterview={() => { setPersonalContextOpen(false); openAssistant("", personalContextQ.data?.interview_done ? "auto" : "interview"); }}
        /></Suspense>}
        {coachOpen && !offline && (
          <Suspense fallback={null}><Assistant
            open={coachOpen}
            mode={assistantMode}
            initialPrompt={assistantPrompt}
            onClose={() => { liveCoachRef.current = false; setCoachOpen(false); setAssistantPrompt(""); void personalContextQ.refetch(); }}
            onDone={() => { refresh(); void personalContextQ.refetch(); }}
            onLiveChange={(on) => { liveCoachRef.current = on; }}
          /></Suspense>
        )}
        {digest && !reminderToken && (
          <DigestSheet
            kind={digest}
            items={todayItems}
            todayIso={gregorianToday}
            jalaliToday={jalaliToday}
            onClose={() => setDigest(null)}
            onOpen={(item) => { setDigest(null); setOpenItem(item); }}
            onDone={(item) => void markDone(item.id, item)}
            onDefer={(item) => deferItem(item.id, item)}
            onDeferAll={deferMany}
          />
        )}
        {reminderToken && (
          <Suspense fallback={null}><ReminderQuickCard
            token={reminderToken}
            fallbackItemId={reminderItemId}
            onClose={closeReminderCard}
            onActed={(result) => {
              navigator.serviceWorker?.controller?.postMessage({ type: "close-item-notifications", item_id: result.item_id });
              void refresh();
            }}
            onOpenItem={(itemId) => {
              setReminderToken(null);
              const found = items.find((row) => row.id === itemId);
              if (found) {
                setTab("today");
                setOpenItem(found);
                return;
              }
              handledItemLinkRef.current = false;
              window.history.replaceState({}, "", `${window.location.pathname}?item=${encodeURIComponent(itemId)}`);
              void refresh();
            }}
          /></Suspense>
        )}
        {deletedToast && (
          <div role="status" aria-live="polite" data-testid="delete-toast" className="fixed inset-x-4 bottom-20 z-50 mx-auto flex max-w-[448px] items-center justify-between gap-3 rounded-2xl border border-ink bg-ink px-4 py-3 text-surface shadow-lg" dir="rtl">
            <p className="min-w-0 flex-1 truncate text-sm font-medium">{deletedToast.label}</p>
            <button type="button" className="min-h-10 shrink-0 rounded-xl bg-surface px-3 text-xs font-bold text-ink" onClick={() => void restoreDeleted(deletedToast.batchId)}>بازگردانی</button>
          </div>
        )}

        <CaptureBar
            focusSignal={captureFocus}
            dueHint={tab === "calendar" ? pendingDueLabel : null}
            remindTime={pendingRemindTime}
            onRemindTimeChange={setPendingRemindTime}
            relativeTime={tab !== "calendar" || !pendingDue || pendingDue === gregorianToday}
            onClearDue={() => {
              setPendingDue(null);
              setPendingDueLabel(null);
              setPendingRemindTime(null);
            }}
            onCapture={capture}
          />

        <nav aria-label="بخش‌های اصلی" className="shrink-0 bg-surface border-t border-border pb-[env(safe-area-inset-bottom)] shadow-xs">
          <div className="flex justify-around items-center h-14">
            {(
              [
                ["today", "امروز", CheckCircle2],
                ["tree", "سلسله مراتب", ListTree],
                ["calendar", "تقویم", Calendar],
              ] as const
            ).map(([id, label, Icon]) => (
              <button
                key={id}
                onClick={() => {
                  setTab(id);
                  if (id === "calendar") setCalendarVisited(true);
                  if (id !== "calendar" && tab === "calendar") {
                    setPendingDue(null);
                    setPendingDueLabel(null);
                    setPendingRemindTime(null);
                  }
                  if (id === "today") void refreshToday();
                }}
                aria-current={tab === id ? "page" : undefined}
                className={cn(
                  "flex flex-col items-center justify-center gap-1 flex-1 min-w-0 px-1 min-h-[48px] transition-colors",
                  tab === id ? "text-accent font-bold" : "text-ink-muted hover:text-ink"
                )}
              >
                <Icon className="w-5 h-5" />
                <span className="text-xs font-semibold text-center leading-tight">{label}</span>
              </button>
            ))}
          </div>
        </nav>
      </div>
    </div>
  );
}

function OfflineQueuePanel({
  operations,
  legacyCaptures,
  offline,
  hasAccount,
  itemTitle,
  onRetry,
  onReapply,
  onDiscard,
  onImportLegacy,
  onDiscardLegacy,
}: {
  operations: OfflineOperation[];
  legacyCaptures: Array<{ title: string; key: string }>;
  offline: boolean;
  hasAccount: boolean;
  itemTitle: (id: string) => string;
  onRetry: (operationId: string) => void;
  onReapply: (operation: OfflineOperation) => void;
  onDiscard: (operationId: string) => void;
  onImportLegacy: () => void;
  onDiscardLegacy: () => void;
}) {
  if (!operations.length && !legacyCaptures.length) return null;
  const pending = operations.filter((row) => row.status === "pending").length;
  const conflicts = operations.filter((row) => row.status === "conflicted").length;
  const rejected = operations.filter((row) => row.status === "rejected").length;
  const synced = operations.filter((row) => row.status === "synced").length;
  const name = (row: OfflineOperation) => {
    if (row.kind === "capture") return String(row.payload.title || "ثبت کار");
    if (row.kind === "checkin") return `${itemTitle(row.target_id || "")} · ${row.payload.result === "done" ? "انجام شد" : row.payload.result === "partly" ? "بخشی انجام شد" : "شروع نشد"}`;
    if (row.kind === "primary_focus") return "تغییر تمرکز اصلی";
    if (row.kind === "commitment") return "تعهد اصلی امروز";
    return itemTitle(row.target_id || "");
  };
  const stateLabel = (row: OfflineOperation) => row.status === "pending" ? "منتظر همگام‌سازی" : row.status === "rejected" ? "سرور نپذیرفت" : row.status === "conflicted" ? "نیازمند بررسی" : "همگام شد";
  return (
    <section className="rounded-2xl border border-warning/40 bg-warning-soft/30 p-3.5 shadow-xs" aria-labelledby="offline-queue-title">
      <div className="flex items-center justify-between gap-2">
        <h3 id="offline-queue-title" className="text-sm font-bold text-ink">همگام‌سازی کارهای دستگاه</h3>
        <span className="text-xs text-ink-muted">در صف {pending} · بررسی {conflicts + rejected} · انجام‌شده {synced}</span>
      </div>
      <ul className="mt-2 space-y-2">
        {[...operations.filter((row) => row.status !== "synced").reverse(), ...operations.filter((row) => row.status === "synced").slice(-3).reverse()].map((row) => (
          <li key={row.operation_id} className="rounded-xl border border-border bg-surface p-3 shadow-xs">
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <p className="break-words text-sm font-bold text-ink">{name(row)}</p>
                <p className={`mt-1 text-xs font-semibold ${row.status === "synced" ? "text-accent" : row.status === "pending" ? "text-warning" : "text-danger"}`}>{stateLabel(row)}</p>
                {row.error_message && <p className="mt-1 break-words text-xs leading-5 text-ink-muted">{row.error_message}</p>}
              </div>
              {row.status !== "synced" && <button type="button" onClick={() => onDiscard(row.operation_id)} className="min-h-11 shrink-0 rounded-lg px-2 text-xs font-bold text-ink-secondary hover:text-ink underline">حذف</button>}
            </div>
            {row.status !== "synced" && (
              <div className="mt-2 flex flex-wrap gap-2">
                {(row.status === "pending" || row.status === "rejected") && <button type="button" disabled={offline} onClick={() => onRetry(row.operation_id)} className="min-h-11 rounded-xl bg-accent text-accent-ink px-3 text-xs font-bold hover:bg-accent-hover disabled:opacity-40 transition-colors">تلاش دوباره</button>}
                {row.status === "conflicted" && row.error_code !== "workspace_mismatch" && <button type="button" disabled={offline} onClick={() => onReapply(row)} className="min-h-11 rounded-xl bg-accent text-accent-ink px-3 text-xs font-bold hover:bg-accent-hover disabled:opacity-40 transition-colors">تازه‌سازی و اعمال دوباره</button>}
              </div>
            )}
          </li>
        ))}
      </ul>
      {legacyCaptures.length > 0 && (
        <div className="mt-3 rounded-xl border border-accent/25 bg-accent-soft/40 p-3">
          <p className="text-xs leading-5 text-ink">{legacyCaptures.length} ثبت آفلاین از نسخهٔ قبلی حساب مشخصی ندارند و تا انتخاب شما به هیچ حسابی منتقل نمی‌شوند.</p>
          <div className="mt-2 flex flex-wrap gap-2">
            <button type="button" disabled={!hasAccount} onClick={onImportLegacy} className="min-h-11 rounded-xl bg-accent text-accent-ink px-3 text-xs font-bold disabled:opacity-40">انتقال به این حساب</button>
            <button type="button" onClick={onDiscardLegacy} className="min-h-11 rounded-lg px-3 text-xs font-bold text-ink-secondary hover:text-ink underline">حذف ثبت‌های قدیمی</button>
          </div>
        </div>
      )}
    </section>
  );
}
