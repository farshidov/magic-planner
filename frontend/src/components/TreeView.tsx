import { useEffect, useMemo, useRef, useState } from "react";
import {
  DndContext,
  DragOverlay,
  PointerSensor,
  closestCenter,
  pointerWithin,
  useDraggable,
  useDroppable,
  useSensor,
  useSensors,
  type CollisionDetection,
  type DragEndEvent,
  type DragStartEvent,
} from "@dnd-kit/core";
import { Bell, Folder, Repeat2, ChevronDown, ChevronLeft, GripVertical, Inbox, Plus, Search, Target, X } from "lucide-react";
import { LookIcon, statusLook } from "../statusStyle";
import { MetricLoud } from "./MetricLoud";
import { RoutineStateNote, RoutineStrips } from "./RoutineStrip";
import { HIERARCHY, NEXT_CHILD, hasKpi, metricCaption } from "../copy";
import { canAttach, wouldCycle } from "../hierarchyRules";
import { faDigits, isoToJalaliPretty } from "../jalali";
import { OKR_LABEL, RECURRENCE_LABEL, STATUS_LABEL, type OkrLevel, type RoutineStrip, type WorkItem } from "../types";
import { cn } from "../lib/utils";

import { TimeSheet } from "./TimePickerSheet";

export interface NewTreeItem {
  title: string;
  okr_level: OkrLevel;
  parent_id?: string | null;
  is_project?: boolean;
  recurrence?: "daily" | "weekly";
  remind_time?: string | null;
}

interface Props {
  items: WorkItem[];
  onOpen: (item: WorkItem) => void;
  onMetric: (id: string, current: number) => void;
  onCreate: (body: NewTreeItem) => Promise<void>;
  onReparent: (childId: string, parentId: string) => Promise<void>;
  onProposeAttach: (childId: string, parentId: string) => Promise<void>;
  proposing?: boolean;
  /** 14-day routine history from /api/stats/ (one row per series). */
  routines?: RoutineStrip[];
}

const faN = (n: number) => new Intl.NumberFormat("fa-IR").format(n);

/** Bar + plain words for a goal (mean of measurable KRs) or an initiative (its direct tasks). */
type Progress = { pct: number; text: string; tone: "objective" | "initiative" };

function krPercent(kr: WorkItem): number | null {
  if (kr.metric_target == null || kr.metric_target <= 0 || kr.metric_current == null) return null;
  return Math.max(0, Math.min(100, Math.round((kr.metric_current / kr.metric_target) * 100)));
}

function progressOf(item: WorkItem, children: WorkItem[], isHistory: (c: WorkItem) => boolean): Progress | null {
  if (item.okr_level === "objective") {
    const values = children.filter((c) => c.okr_level === "key_result" && c.status !== "dropped").map(krPercent).filter((v): v is number => v != null);
    if (!values.length) return null;
    const pct = Math.round(values.reduce((a, b) => a + b, 0) / values.length);
    return { pct, text: `میانگین ${faN(values.length)} نتیجهٔ کلیدی`, tone: "objective" };
  }
  if (item.okr_level === "initiative") {
    const tasks = children.filter((c) => (c.okr_level === "task" || !c.okr_level) && !isHistory(c));
    const done = tasks.filter((c) => c.status === "done").length;
    const active = tasks.filter((c) => c.status === "not_started" || c.status === "in_progress").length;
    const stopped = tasks.filter((c) => c.status === "dropped").length;
    if (done + active === 0) return null;
    const pct = Math.round((done / (done + active)) * 100);
    return { pct, text: `${faN(done)} از ${faN(done + active)} وظیفه انجام شد${stopped ? `، ${faN(stopped)} متوقف یا کنار گذاشته` : ""}`, tone: "initiative" };
  }
  return null;
}

/** Each level reads differently at a glance: goals heavy and tinted, tasks light and compact. */
const LEVEL_ACCENT: Record<OkrLevel, string> = {
  objective: "border-r-[6px] border-r-objective bg-objective-soft py-3",
  key_result: "border-r-4 border-r-key-result bg-key-result-soft py-2.5",
  initiative: "border-r-4 border-r-initiative bg-initiative-soft/60 py-2.5",
  task: "border-r-2 border-r-task bg-surface py-2",
};
const LEVEL_TITLE: Record<OkrLevel, string> = {
  objective: "text-base font-bold",
  key_result: "text-sm font-semibold",
  initiative: "text-sm font-semibold",
  task: "text-sm font-normal",
};
const LEVEL_BADGE: Record<OkrLevel, string> = {
  objective: "bg-objective text-surface",
  key_result: "bg-key-result text-surface",
  initiative: "bg-initiative text-surface",
  task: "bg-task-soft text-ink-secondary",
};

/** Open work first by deadline (overdue and soonest first), then urgency, importance and priority; undated last. */
const PRIORITY_RANK: Record<string, number> = { critical: 0, high: 1, medium: 2, low: 3 };
export function sortOpenWork(rows: WorkItem[]): WorkItem[] {
  return rows.slice().sort((a, b) => {
    const dueA = a.due_on || "9999-12-31";
    const dueB = b.due_on || "9999-12-31";
    if (dueA !== dueB) return dueA < dueB ? -1 : 1;
    const urgency = (b.urgency ?? 1) - (a.urgency ?? 1);
    if (urgency) return urgency;
    const importance = (b.importance ?? 1) - (a.importance ?? 1);
    if (importance) return importance;
    const priority = (PRIORITY_RANK[a.priority || "medium"] ?? 2) - (PRIORITY_RANK[b.priority || "medium"] ?? 2);
    if (priority) return priority;
    return a.created_at < b.created_at ? -1 : 1;
  });
}

const innerMostPointer: CollisionDetection = (args) => {
  const pointer = pointerWithin(args);
  if (!pointer.length) return closestCenter(args);
  return [...pointer]
    .sort((a, b) => {
      const ra = args.droppableRects.get(a.id);
      const rb = args.droppableRects.get(b.id);
      const sa = ra ? ra.width * ra.height : Number.POSITIVE_INFINITY;
      const sb = rb ? rb.width * rb.height : Number.POSITIVE_INFINITY;
      return sa - sb;
    })
    .slice(0, 1);
};

export function TreeView({
  items,
  onOpen,
  onMetric,
  onCreate,
  onReparent,
  onProposeAttach,
  proposing,
  routines = [],
}: Props) {
  const [routineView, setRoutineView] = useState(false);
  const [cadence, setCadence] = useState<"daily" | "weekly">("daily");
  const [reminder, setReminder] = useState<string | null>(null);
  const [timeOpen, setTimeOpen] = useState(false);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [adding, setAdding] = useState<{ parentId: string | null; level: OkrLevel } | null>(null);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState("");
  const [query, setQuery] = useState("");
  const [searchOpen, setSearchOpen] = useState(false);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [overId, setOverId] = useState<string | null>(null);
  const skipOpen = useRef(false);

  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { delay: 280, tolerance: 8 } })
  );

  const byParent = useMemo(() => {
    const m = new Map<string | "root", WorkItem[]>();
    for (const i of items) {
      const k = i.parent_id ?? "root";
      if (!m.has(k)) m.set(k, []);
      m.get(k)!.push(i);
    }
    return m;
  }, [items]);

  const byId = useMemo(() => new Map(items.map((i) => [i.id, i])), [items]);
  const roots = items.filter((i) => !i.parent_id && i.okr_level === "objective");
  const isProject = (i: WorkItem) => i.is_project && i.okr_level === "initiative";
  const projects = sortOpenWork(items.filter((i) => !i.parent_id && isProject(i) && !["done", "dropped"].includes(i.status)));
  const projectIds = new Set(projects.map((i) => i.id));
  const orphanRows = items.filter((i) => !i.parent_id && i.okr_level !== "objective" && !projectIds.has(i.id));
  const orphans = sortOpenWork(orphanRows.filter((i) => i.status !== "done" && i.status !== "dropped"));
  const orphansDone = orphanRows.filter((i) => i.status === "done" || i.status === "dropped");
  const needle = query.trim().toLowerCase();
  const matches = needle ? items.filter((i) => i.title.toLowerCase().includes(needle)) : null;
  const activeItem = activeId ? byId.get(activeId) : undefined;
  const overItem = overId ? byId.get(overId) : undefined;
  const overLegal =
    Boolean(activeItem && overItem && activeItem.id !== overItem.id) &&
    canAttach(activeItem?.okr_level, overItem?.okr_level) &&
    !wouldCycle(byId, activeItem!.id, overItem!.id);
  const overGap = Boolean(activeItem && overItem && activeItem.id !== overItem.id && overId && !overLegal);

  const submit = async () => {
    if (!adding || !draft.trim() || busy) return;
    setBusy(true);
    setFormError("");
    try {
      await onCreate({
        title: draft.trim(),
        okr_level: adding.level,
        parent_id: adding.parentId,
        ...(!adding.parentId && adding.level === "initiative" ? { is_project: true } : {}),
        ...(!adding.parentId && adding.level === "task" ? { recurrence: cadence, remind_time: reminder } : {}),
      });
      setDraft("");
      setAdding(null);
    } catch (e) {
      setFormError(e instanceof Error ? e.message : "ساخته نشد");
    } finally {
      setBusy(false);
    }
  };

  const startRoot = (level: OkrLevel) => {
    setAdding({ parentId: null, level });
    setFormError("");
    setDraft("");
    setReminder(null);
    setCadence("daily");
  };

  const handleDragStart = (event: DragStartEvent) => {
    setActiveId(String(event.active.id));
    skipOpen.current = true;
  };

  /** Swallow only the click that ends this drag; later taps must open the card again. */
  const releaseOpen = () => {
    window.setTimeout(() => {
      skipOpen.current = false;
    }, 200);
  };

  const handleDragEnd = (event: DragEndEvent) => {
    const childId = String(event.active.id);
    const parentId = event.over ? String(event.over.id) : null;
    setActiveId(null);
    setOverId(null);
    releaseOpen();
    if (!parentId || childId === parentId) return;
    const child = byId.get(childId);
    const parent = byId.get(parentId);
    if (!child || !parent) return;
    if (wouldCycle(byId, childId, parentId)) return;
    if (canAttach(child.okr_level, parent.okr_level)) {
      void onReparent(childId, parentId);
      return;
    }
    void onProposeAttach(childId, parentId);
  };

  const openItem = (item: WorkItem) => {
    if (skipOpen.current) return;
    onOpen(item);
  };

  const nodeProps = {
    byParent,
    expanded,
    setExpanded,
    adding,
    setAdding,
    draft,
    setDraft,
    busy,
    formError,
    onSubmit: submit,
    onOpen: openItem,
    onMetric,
    activeId,
    overId,
    overLegal,
  };

  return (
    <div className="flex-1 overflow-y-auto overflow-x-hidden p-4 pb-28 min-w-0 relative bg-canvas">
      <div className="mb-3">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-xl font-bold text-ink">سلسله‌مراتب</h2>
          {!searchOpen && (
            <button type="button" onClick={() => setSearchOpen(true)} aria-label="جست‌وجو"
              className="flex h-10 w-10 items-center justify-center rounded-full text-ink-secondary hover:bg-surface-subtle hover:text-ink">
              <Search className="h-5 w-5" />
            </button>
          )}
        </div>
        {!matches && (
          <div className="mt-2 grid grid-cols-2 gap-1 rounded-2xl bg-surface-subtle p-1" role="group" aria-label="نمای سلسله‌مراتب">
            {[false, true].map((repeat) => (
              <button key={String(repeat)} type="button" aria-pressed={routineView === repeat} disabled={busy}
                onClick={() => { if (routineView !== repeat) { setRoutineView(repeat); setAdding(null); setFormError(""); } }}
                className="flex min-h-11 items-center justify-center gap-1 rounded-xl text-xs font-bold text-ink-secondary aria-pressed:bg-surface aria-pressed:text-accent aria-pressed:shadow-sm">
                {repeat ? <Repeat2 size={16} aria-hidden /> : <Target size={16} aria-hidden />}
                {repeat ? "کارهای تکراری" : "هدف‌ها و پروژه‌ها"}
              </button>
            ))}
          </div>
        )}
      </div>

      {searchOpen && (
        <div className="relative mb-3">
          <Search className="pointer-events-none absolute start-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-muted" aria-hidden />
          <input
            autoFocus
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Escape") { setQuery(""); setSearchOpen(false); } }}
            aria-label="جست‌وجو در هدف‌ها و کارها"
            placeholder="جست‌وجو در هدف‌ها و کارها…"
            className="w-full rounded-xl border border-border bg-surface py-2.5 pe-11 ps-9 text-base text-ink placeholder:text-ink-muted focus:outline-none focus:ring-2 focus:ring-accent/40"
          />
          <button type="button" onClick={() => { setQuery(""); setSearchOpen(false); }} aria-label="بستن جست‌وجو"
            className="absolute end-1 top-1/2 flex h-9 w-9 -translate-y-1/2 items-center justify-center rounded-lg text-ink-muted hover:text-ink">
            <X className="h-4 w-4" />
          </button>
        </div>
      )}

      {!matches && (
        <>
          {routineView ? (
            <div className="mb-3 space-y-3">
              <p className="text-xs leading-6 text-ink-secondary">با انجام هر نوبت، نوبت بعدی ساخته می‌شود. برای قطع تکرار، کار را باز کنید و «یک‌بار» را بزنید.</p>
              <button type="button" onClick={() => startRoot("task")}
                className="flex min-h-11 w-full items-center justify-center gap-1 rounded-xl bg-accent text-sm font-bold text-accent-ink">
                <Plus size={16} />افزودن کار تکراری
              </button>
            </div>
          ) : (
            <div className="mb-4 grid grid-cols-2 gap-2">
              <button type="button" onClick={() => startRoot("objective")}
                className="rounded-2xl border border-border bg-surface p-3 text-start">
                <span className="flex items-center gap-1 text-sm font-bold text-accent"><Plus size={16} />{HIERARCHY.addObjective}</span>
                <span className="mt-1 block text-[11px] leading-5 text-ink-secondary">نتیجه‌ای که می‌خواهید به آن برسید</span>
              </button>
              <button type="button" onClick={() => startRoot("initiative")}
                className="rounded-2xl border border-border bg-surface p-3 text-start">
                <span className="flex items-center gap-1 text-sm font-bold text-accent"><Plus size={16} />پروژهٔ مستقل</span>
                <span className="mt-1 block text-[11px] leading-5 text-ink-secondary">چند کار با یک پایان مشخص</span>
              </button>
            </div>
          )}
          {adding?.parentId === null && (
            <InlineAdd label={routineView ? "نام کار تکراری" : adding.level === "initiative" ? "نام پروژه" : HIERARCHY.addObjective}
              value={draft} busy={busy} error={formError} onChange={setDraft}
              onCancel={() => { setAdding(null); setFormError(""); }} onSubmit={submit}>
              {routineView && (
                <>
                  <div className="grid grid-cols-2 gap-2">
                    {(["daily", "weekly"] as const).map((value) => (
                      <button key={value} type="button" aria-pressed={cadence === value} onClick={() => setCadence(value)}
                        className="min-h-11 rounded-xl bg-surface-subtle text-sm font-semibold text-ink aria-pressed:bg-accent aria-pressed:text-accent-ink">
                        {RECURRENCE_LABEL[value]}
                      </button>
                    ))}
                  </div>
                  <button type="button" onClick={() => setTimeOpen(true)}
                    className="flex min-h-11 items-center justify-between rounded-xl bg-accent-soft px-3 text-xs font-semibold text-accent">
                    <span className="flex items-center gap-1"><Bell size={16} />{reminder ? faDigits(reminder) : "افزودن یادآوری"}</span>
                    از امروز
                  </button>
                  <TimeSheet open={timeOpen} title="ساعت یادآوری" relative context={draft || RECURRENCE_LABEL[cadence]}
                    clearLabel="حذف یادآوری" onClose={() => setTimeOpen(false)} value={reminder} onChange={setReminder} />
                </>
              )}
            </InlineAdd>
          )}
          {!routineView && (
            <div className="mb-2" data-testid="tree-goals-header">
              <h3 className="flex min-h-9 items-center gap-1.5 text-sm font-bold text-ink">
                <Target className="h-4 w-4 text-accent" aria-hidden />درخت هدف‌ها
                <span className="rounded-full bg-accent-soft px-2 py-0.5 text-xs text-accent">{faN(roots.length)}</span>
              </h3>
              <p className="text-xs text-ink-muted">{HIERARCHY.legend}</p>
            </div>
          )}
        </>
      )}

      {/* Search matches */}
      {matches && (
        <div className="space-y-2 mb-4">
          {matches.length === 0 && (
            <p className="text-sm text-ink-secondary py-4 text-center">موردی با این عنوان یافت نشد.</p>
          )}
          {matches.map((item) => {
            const parent = item.parent_id ? byId.get(item.parent_id) : undefined;
            const when = item.due_on || item.planned_on;
            const closed = item.status === "done" || item.status === "dropped";
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => onOpen(item)}
                className="w-full text-right bg-surface border border-border rounded-xl p-3 hover:bg-surface-subtle transition-colors shadow-xs"
              >
                <span className="flex items-center justify-between gap-2">
                  <span className="text-xs text-accent font-semibold">{isProject(item) ? "پروژه" : item.okr_level ? OKR_LABEL[item.okr_level] : "کار"}</span>
                  <span className="flex items-center gap-1 text-[11px] text-ink-muted">
                    <LookIcon look={statusLook(item.status)} size="sm" />
                    {STATUS_LABEL[item.status]}
                  </span>
                </span>
                <span className={cn("mt-0.5 block text-sm font-medium break-words", closed ? "text-ink-muted line-through" : "text-ink")}>{item.title}</span>
                {(parent || when) && (
                  <span className="mt-1 block text-[11px] text-ink-muted">
                    {[parent ? `زیر «${parent.title}»` : "", when ? faDigits(isoToJalaliPretty(when)) : ""].filter(Boolean).join(" · ")}
                  </span>
                )}
                <RoutineStateNote item={item} className="mt-1" />
              </button>
            );
          })}
        </div>
      )}

      {!matches && routineView && <RoutineStrips strips={routines} items={items} onOpen={onOpen} />}

      {!routineView && roots.length === 0 && !adding && !matches && (
        <div className="text-center p-8 bg-surface border border-border rounded-2xl text-ink-secondary text-sm shadow-xs">
          {HIERARCHY.empty}
        </div>
      )}

      <DndContext
        sensors={sensors}
        collisionDetection={innerMostPointer}
        onDragStart={handleDragStart}
        onDragOver={(e) => setOverId(e.over ? String(e.over.id) : null)}
        onDragCancel={() => {
          setActiveId(null);
          setOverId(null);
          releaseOpen();
        }}
        onDragEnd={handleDragEnd}
      >
        {!matches && !routineView && roots.map((r) => <Node key={r.id} item={r} level={0} {...nodeProps} />)}

        {!matches && !routineView && projects.length > 0 && (
          <section aria-label="پروژه‌های مستقل" className="mt-5">
            <h3 className="mb-2 flex items-center gap-1 text-sm font-bold text-ink"><Folder size={16} />پروژه‌های مستقل</h3>
            {projects.map((r) => <Node key={r.id} item={r} level={0} {...nodeProps} />)}
          </section>
        )}

        {!matches && !routineView && orphanRows.length > 0 && (
          <section className="mt-8 rounded-2xl border-2 border-dashed border-border bg-surface-subtle/70 p-3" aria-labelledby="tree-orphans-title" data-testid="tree-orphans">
            <div className="mb-2 px-1">
              <h3 id="tree-orphans-title" className="flex items-center gap-1.5 text-sm font-bold text-ink">
                <Inbox className="h-4 w-4 text-ink-secondary" aria-hidden />
                کارهای مستقل
                <span className="rounded-full bg-surface px-2 py-0.5 text-[11px] font-semibold text-ink-secondary">{new Intl.NumberFormat("fa-IR").format(orphanRows.length)}</span>
              </h3>
              <p className="mt-0.5 text-[11px] leading-5 text-ink-muted">بدون والد؛ برای وصل کردن، کارت را نگه دارید و روی یک هدف یا ابتکار بکشید.</p>
            </div>
            {orphans.map((r) => (
              <Node key={r.id} item={r} level={0} {...nodeProps} />
            ))}
            {orphansDone.length > 0 && (
              <details className="mt-3 rounded-xl border border-border bg-surface">
                <summary className="flex min-h-11 cursor-pointer list-none items-center justify-between px-3 text-xs font-semibold text-ink-muted">
                  انجام‌شده و کنارگذاشته ({new Intl.NumberFormat("fa-IR").format(orphansDone.length)})
                  <ChevronDown className="h-4 w-4" aria-hidden />
                </summary>
                <div className="px-1 pb-1">
                  {orphansDone.map((r) => <Node key={r.id} item={r} level={0} {...nodeProps} />)}
                </div>
              </details>
            )}
          </section>
        )}

        <DragOverlay>
          {activeItem ? (
            <div className="rounded-xl bg-surface border border-border border-r-4 border-r-accent px-3 py-2 text-sm font-semibold text-ink shadow-2xl">
              {activeItem.title}
            </div>
          ) : null}
        </DragOverlay>
      </DndContext>

      {overGap && (
        <div className="fixed bottom-24 inset-x-0 z-40 flex justify-center px-4 pointer-events-none">
          <div className="bg-accent text-accent-ink text-xs font-bold rounded-full px-4 py-2 shadow-lg">
            {HIERARCHY.aiGap}
          </div>
        </div>
      )}

      {proposing && (
        <div className="absolute inset-0 z-20 bg-canvas/80 backdrop-blur-xs flex items-center justify-center">
          <div className="bg-surface border border-border rounded-2xl p-4 shadow-lg text-sm font-semibold text-ink">
            در حال پیشنهاد ساختار توسط هوش مصنوعی…
          </div>
        </div>
      )}
    </div>
  );
}

function Node({
  item,
  byParent,
  level,
  expanded,
  setExpanded,
  adding,
  setAdding,
  draft,
  setDraft,
  busy,
  formError,
  onSubmit,
  onOpen,
  onMetric,
  activeId,
  overId,
  overLegal,
}: {
  item: WorkItem;
  byParent: Map<string | "root", WorkItem[]>;
  level: number;
  expanded: Record<string, boolean>;
  setExpanded: React.Dispatch<React.SetStateAction<Record<string, boolean>>>;
  adding: { parentId: string | null; level: OkrLevel } | null;
  setAdding: (v: { parentId: string | null; level: OkrLevel } | null) => void;
  draft: string;
  setDraft: (v: string) => void;
  busy: boolean;
  formError: string;
  onSubmit: () => void;
  onOpen: (item: WorkItem) => void;
  onMetric: (id: string, n: number) => void;
  activeId: string | null;
  overId: string | null;
  overLegal: boolean;
}) {
  const children = byParent.get(item.id) || [];
  // Keep the current occurrence visible. Completed recurring leaves remain
  // accessible by date, without hiding any active descendants or merging titles.
  const isHistory = (child: WorkItem) => (child.status === "done" || child.status === "dropped")
    && (child.recurrence === "daily" || child.recurrence === "weekly")
    && !byParent.has(child.id);
  const history = children.filter(isHistory).sort((a, b) =>
    (b.due_on || b.planned_on || b.created_at).localeCompare(a.due_on || a.planned_on || a.created_at));
  const open = expanded[item.id] !== false;
  const next = item.okr_level ? NEXT_CHILD[item.okr_level] : null;
  const showMetric = hasKpi(item);
  const accent = LEVEL_ACCENT[item.okr_level ?? "task"];
  const isOver = overId === item.id && activeId && activeId !== item.id;
  const legalTarget = Boolean(isOver && overLegal);
  const progress = progressOf(item, children, isHistory);

  return (
    <div className="relative">
      <div className="flex gap-2" style={level > 0 ? { paddingRight: `${level * 1.1}rem` } : undefined}>
        {level > 0 && <div className="w-px shrink-0 self-stretch bg-border" aria-hidden />}
        <DropCard
          item={item}
          accent={accent}
          legalTarget={legalTarget}
          isOver={Boolean(isOver)}
          showMetric={showMetric}
          onOpen={onOpen}
          onMetric={onMetric}
          onToggle={() => setExpanded((p) => ({ ...p, [item.id]: p[item.id] === false ? true : false }))}
          hasChildren={children.length > 0}
          open={open}
          progress={progress}
        />
      </div>
      {next && (
        <div style={{ paddingRight: `${(level + 1) * 1.1}rem` }} className="pb-1">
          <button
            type="button"
            onClick={() => {
              setAdding({ parentId: item.id, level: next.level });
              setDraft("");
              setExpanded((p) => ({ ...p, [item.id]: true }));
            }}
            className="text-[11px] font-semibold text-accent hover:underline py-1 px-1 rounded inline-flex items-center gap-1"
          >
            <Plus className="w-3 h-3 stroke-[2.5]" />
            <span>{next.label}</span>
          </button>
        </div>
      )}
      {adding?.parentId === item.id && next && (
        <div style={{ paddingRight: `${(level + 1) * 1.1}rem` }}>
          <InlineAdd
            label={next.label}
            value={draft}
            busy={busy}
            error={formError}
            onChange={setDraft}
            onCancel={() => setAdding(null)}
            onSubmit={onSubmit}
          />
        </div>
      )}
      {open && children.length === 0 && next && adding?.parentId !== item.id && (
        <p className="text-xs text-ink-muted pb-2" style={{ paddingRight: `${(level + 1) * 1.1}rem` }}>
          {HIERARCHY.childEmpty}
        </p>
      )}
      {open &&
        children.filter((child) => !isHistory(child)).map((c) => (
          <Node
            key={c.id}
            item={c}
            byParent={byParent}
            level={level + 1}
            expanded={expanded}
            setExpanded={setExpanded}
            adding={adding}
            setAdding={setAdding}
            draft={draft}
            setDraft={setDraft}
            busy={busy}
            formError={formError}
            onSubmit={onSubmit}
            onOpen={onOpen}
            onMetric={onMetric}
            activeId={activeId}
            overId={overId}
            overLegal={overLegal}
          />
        ))}
      {open && history.length > 0 && (
        <details className="mb-3 rounded-xl border border-border bg-surface" style={{ marginInlineStart: `${(level + 1) * 1.1}rem` }}>
          <summary className="cursor-pointer py-3 px-3 text-xs font-medium text-ink-secondary">
            {history.some((c) => c.status === "dropped") ? "سوابق تکرار" : "سوابق انجام"} ({faDigits(String(history.length))})
          </summary>
          {history.map((child) => {
            const day = child.due_on || child.planned_on;
            return (
              <button key={child.id} type="button" onClick={() => onOpen(child)}
                className="flex w-full min-h-11 items-center gap-2 border-t border-border px-3 py-2 text-start text-xs text-ink-secondary">
                <LookIcon look={statusLook(child.status)} size="sm" />
                <span className="flex-1 break-words">{child.title}</span>
                {day && <time dateTime={day} className="text-ink-muted">{faDigits(isoToJalaliPretty(day))}</time>}
              </button>
            );
          })}
        </details>
      )}
    </div>
  );
}

function DropCard({
  item,
  accent,
  legalTarget,
  isOver,
  showMetric,
  onOpen,
  onMetric,
  onToggle,
  hasChildren,
  open,
  progress,
}: {
  item: WorkItem;
  accent: string;
  legalTarget: boolean;
  isOver: boolean;
  showMetric: boolean;
  onOpen: (item: WorkItem) => void;
  onMetric: (id: string, n: number) => void;
  onToggle: () => void;
  hasChildren: boolean;
  open: boolean;
  progress?: Progress | null;
}) {
  const { attributes, listeners, setNodeRef: setDrag, isDragging } = useDraggable({ id: item.id });
  const { setNodeRef: setDrop } = useDroppable({ id: item.id });

  return (
    <div
      ref={(node) => {
        setDrag(node);
        setDrop(node);
      }}
      className={cn(
        "flex-1 min-w-0 flex flex-wrap items-start gap-1 ps-1 pe-3 my-1 rounded-2xl border border-border shadow-xs transition-colors",
        accent,
        isDragging && "opacity-40",
        legalTarget && "ring-2 ring-accent border-accent",
        isOver && !legalTarget && "ring-2 ring-warning/80 border-warning"
      )}
      {...listeners}
    >
      <button
        type="button"
        {...attributes}
        aria-label={`جابه‌جایی: ${item.title}`}
        className="grid min-h-[44px] w-6 -my-2 shrink-0 place-items-center text-ink-muted/70 hover:text-ink"
      >
        <GripVertical className="w-4 h-4" />
      </button>

      <button
        type="button"
        disabled={!hasChildren}
        aria-label={
          hasChildren
            ? open
              ? `بستن زیرمجموعه‌ها: ${item.title}`
              : `باز کردن زیرمجموعه‌ها: ${item.title}`
            : undefined
        }
        onPointerDown={(e) => e.stopPropagation()}
        onClick={(e) => {
          e.stopPropagation();
          onToggle();
        }}
        className={cn(
          "grid min-h-[44px] w-7 -my-2 shrink-0 place-items-center text-ink-muted hover:text-ink transition-colors",
          !hasChildren && "hidden"
        )}
      >
        {open ? <ChevronDown className="w-4 h-4" /> : <ChevronLeft className="w-4 h-4" />}
      </button>

      <button
        type="button"
        aria-label={`جزئیات ${item.is_project && item.okr_level === "initiative" ? "پروژه" : OKR_LABEL[item.okr_level || "task"]}: ${item.title}`}
        onClick={() => onOpen(item)}
        className="flex-1 text-right min-w-0 py-0.5"
      >
        {/* Level label on the start side, status as an icon alone in the top-left corner, faint line under them. */}
        <div className="flex items-center justify-between gap-2 border-b border-border/40 pb-1.5 mb-1.5">
          {item.okr_level && (
            <span className={cn("text-[11px] font-semibold px-2 py-0.5 rounded-lg", LEVEL_BADGE[item.okr_level])}>
              {item.is_project && item.okr_level === "initiative" ? "پروژه" : OKR_LABEL[item.okr_level]}
            </span>
          )}
          {item.okr_level !== "objective" && (() => {
            const look = statusLook(item.status);
            return (
              <span title={STATUS_LABEL[item.status]} aria-label={STATUS_LABEL[item.status]} className="shrink-0">
                <LookIcon look={look} />
              </span>
            );
          })()}
        </div>
        <h4
          className={cn(
            "leading-snug break-words ps-3",
            LEVEL_TITLE[item.okr_level || "task"],
            item.status === "done" || item.status === "dropped" ? "text-ink-muted line-through" : "text-ink"
          )}
        >
          {item.title}
        </h4>
        {(() => {
          // Ended routines keep their old cadence in recurrence_stopped_from.
          const cadence = item.recurrence === "daily" || item.recurrence === "weekly"
            ? item.recurrence
            : item.recurrence_stopped_from === "daily" || item.recurrence_stopped_from === "weekly" ? item.recurrence_stopped_from : null;
          if (!cadence) return null;
          const live = item.routine_state !== "ended" && item.routine_state !== "paused" && !item.recurrence_stop_reason;
          return (
            <span className="mt-1 flex flex-wrap items-center gap-1.5 ps-3 text-xs text-ink-muted">
              {RECURRENCE_LABEL[cadence]}
              {live && item.jalali_due?.pretty && ` · ${faDigits(item.jalali_due.pretty)}`}
              <RoutineStateNote item={item} />
            </span>
          );
        })()}
        {progress && (
          <span className="mt-2 block ps-3">
            <span className="flex items-center justify-between gap-2 text-[11px] text-ink-muted">
              <span>{progress.text}</span>
              <b className={cn("text-sm font-bold tabular-nums", progress.tone === "objective" ? "text-objective" : "text-initiative")}>{faN(progress.pct)}٪</b>
            </span>
            <span
              role="progressbar"
              aria-label={item.title}
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={progress.pct}
              aria-valuetext={`${faN(progress.pct)} درصد، ${progress.text}`}
              className="mt-1 block h-1.5 overflow-hidden rounded-full bg-track"
            >
              <i className={cn("block h-full rounded-full", progress.tone === "objective" ? "bg-objective" : "bg-initiative")} style={{ width: `${progress.pct}%` }} />
            </span>
          </span>
        )}
      </button>

      {showMetric && (
        <div className="basis-full min-w-0 border-t border-border pt-2" onPointerDown={(e) => e.stopPropagation()}>
          <MetricLoud item={item} onMetric={onMetric} compact caption={metricCaption(item.okr_level)} />
        </div>
      )}
    </div>
  );
}

function InlineAdd({
  children,
  label,
  value,
  busy,
  error,
  onChange,
  onCancel,
  onSubmit,
}: {
  children?: React.ReactNode;
  label: string;
  value: string;
  busy: boolean;
  error?: string;
  onChange: (v: string) => void;
  onCancel: () => void;
  onSubmit: () => void;
}) {
  const box = useRef<HTMLFormElement>(null);
  useEffect(() => {
    box.current?.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
  }, []);

  return (
    <form
      ref={box}
      className="flex flex-col gap-2 mb-3 bg-surface border border-border p-3 rounded-2xl shadow-xs"
      onSubmit={(e) => {
        e.preventDefault();
        onSubmit();
      }}
    >
      <div className="flex gap-2">
        <input
          autoFocus
          value={value}
          onChange={(e) => onChange(e.target.value)}
          aria-label={label} placeholder={label}
          className="min-w-0 flex-1 bg-surface-subtle border border-border rounded-xl px-3 py-2 text-base text-ink placeholder:text-ink-muted focus:outline-none focus:ring-2 focus:ring-accent/40"
        />
        <button
          type="submit"
          disabled={busy || !value.trim()}
          onMouseDown={(e) => e.preventDefault()}
          className="shrink-0 px-4 min-h-[44px] bg-accent text-accent-ink rounded-xl text-sm font-semibold hover:bg-accent-hover disabled:opacity-40 transition-colors"
        >
          افزودن
        </button>
        <button
          type="button"
          onClick={onCancel}
          className="shrink-0 px-3 min-h-[44px] text-xs font-medium text-ink-secondary hover:text-ink"
        >
          انصراف
        </button>
      </div>
      {children}
      {error && <p className="text-xs text-danger font-medium">{error}</p>}
    </form>
  );
}
