/** Everyday Persian labels. API still uses codes. Imp/Urg on tasks are High/Low (sheet). */

import { addDaysIso, faDigits, prettyIso } from "./jalali";

export const SCALE_OPTIONS = [
  { value: 1, label: "کم" },
  { value: 2, label: "متوسط" },
  { value: 3, label: "زیاد" },
] as const;

/** Sheet Tasks.Importance / Tasks.Urgency — High/Low only. Default کم. */
export const SCALE_HI_LO = [
  { value: 1, label: "کم" },
  { value: 3, label: "زیاد" },
] as const;

export const THEMES = ["ثروت آفرینی", "رشد (تخصص)", "روابط", "آسایش", "سلامت"] as const;

export const PRIORITY_OPTIONS = [
  { value: "critical", label: "بحرانی" },
  { value: "high", label: "زیاد" },
  { value: "medium", label: "متوسط" },
  { value: "low", label: "کم" },
] as const;

export const KR_STATUS_OPTIONS = [
  { value: "active", label: "فعال" },
  { value: "achieved_early", label: "زودتر تمام شد" },
  { value: "superseded", label: "جایگزین شد" },
  { value: "dropped", label: "کنار گذاشته شده" },
] as const;

export const VOICES = [
  "marin",
  "cedar",
  "coral",
  "sage",
  "alloy",
  "ash",
  "ballad",
  "echo",
  "shimmer",
  "verse",
] as const;

export const THINKING_OPTIONS = [
  { value: "medium", label: "متوسط" },
  { value: "high", label: "زیاد" },
  { value: "xhigh", label: "خیلی زیاد" },
] as const;

export function scaleLabel(n: number | null | undefined): string {
  if (n === 1) return "کم";
  if (n === 2) return "متوسط";
  if (n === 3) return "زیاد";
  return "—";
}

export function clipTitle(title: string, max = 36): string {
  const t = title.trim();
  if (t.length <= max) return t;
  return `${t.slice(0, max - 1)}…`;
}

/** Levels: Objective → KR → Initiative → Task. KPI hangs on initiative/task. */
export const HIERARCHY = {
  addObjective: "افزودن هدف",
  addKeyResult: "افزودن نتیجه کلیدی",
  addInitiative: "افزودن ابتکار عمل",
  addTask: "افزودن وظیفه",
  legend: "هدف ← نتیجه کلیدی ← ابتکار عمل ← وظیفه",
  metricHint: "نتیجه کلیدی همیشه هدف عددی و فعلی دارد. معیار روی ابتکار و وظیفه اختیاری است.",
  empty: "هنوز هدفی نیست. «افزودن هدف» را بزنید.",
  childEmpty: "هنوز زیرمجموعه‌ای ندارد.",
  defineTask: "تعریف کار",
  capturePlaceholder: "کار تازه را بنویسید",
  dragHint: "کارت را نگه دارید و روی والد بگذارید.",
  aiGap: "هوش مصنوعی لایه میانی را پیشنهاد می‌کند",
} as const;

export const COACH = {
  title: "گفتگوی زنده",
  hint: "شروع را بزنید تا به مدل زنده وصل شوید، یا بنویسید. سلام پیش‌نویس نمی‌سازد.",
  start: "شروع",
  stop: "قطع",
  send: "بفرست",
  connected: "متصل",
  you: "شما",
  bot: "ربات",
  cream: "پیش‌نویس",
  confirm: "تأیید",
  reject: "رد",
  revise: "اصلاح",
  voice: "صدا",
  thinking: "تفکر",
  memory: "حافظه",
  mine: "کارهای من",
  create: "ایجاد",
  edit: "اصلاح",
  chore: "کار روزانه",
  emptyMine: "برای امروز کاری نیست.",
} as const;

export const NEXT_CHILD: Record<
  "objective" | "key_result" | "initiative" | "task",
  { level: "objective" | "key_result" | "initiative" | "task"; label: string } | null
> = {
  objective: { level: "key_result", label: HIERARCHY.addKeyResult },
  key_result: { level: "initiative", label: HIERARCHY.addInitiative },
  initiative: { level: "task", label: HIERARCHY.addTask },
  task: null,
};

export function canHaveMetric(level: string | null | undefined): boolean {
  return level === "key_result";
}

export function hasKpi(
  item: {
    okr_level?: string | null;
    metric_target?: number | null;
    metric_current?: number | null;
    metric_unit?: string | null;
  } | null | undefined
): boolean {
  if (!item) return false;
  if (item.okr_level === "key_result") return true;
  if (item.okr_level === "initiative" || item.okr_level === "task") {
    return item.metric_target != null || item.metric_current != null || Boolean(item.metric_unit);
  }
  return false;
}

export function allowsOptionalKpi(level: string | null | undefined): boolean {
  return level === "initiative" || level === "task";
}

export function metricCaption(level: string | null | undefined): string {
  if (level === "key_result") return "عدد نتیجه کلیدی";
  return "معیار";
}

export function hasImportanceUrgency(level: string | null | undefined): boolean {
  return !level || level === "task";
}

/** Undo-toast line for the next copy of a repeating task, or null when none was made. */
export function nextOccurrenceCopy(spawnedDueOn: string | null | undefined, today: string): string | null {
  if (!spawnedDueOn) return null;
  if (today && spawnedDueOn === addDaysIso(today, 1)) return "نوبت فردا ساخته شد";
  if (today && spawnedDueOn === addDaysIso(today, 7)) return "نوبت هفتهٔ بعد ساخته شد";
  return `نوبت بعدی برای ${faDigits(prettyIso(spawnedDueOn))} ساخته شد`;
}
