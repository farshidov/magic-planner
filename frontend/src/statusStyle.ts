/**
 * One look per status and flag, used everywhere (sheet chips, tree badges, Today rows, assistant
 * drafts), so they can be told apart by colour AND shape (icon), not colour alone.
 *
 * Icons and colours:
 *   شروع نشده circle-dashed #94A3B8 · در حال انجام loader-circle #3B82F6 · انجام شده circle-check #22C55E
 *   کنار گذاشته شده circle-x #64748B · فوری zap #EF4444 · مهم flag #F59E0B
 * Colours are the --color-status-* / --color-flag-* tokens in index.css. Render icons with
 * <LookIcon> so size and stroke width stay uniform.
 */
import { createElement } from "react";
import { CircleCheck, CircleDashed, CircleX, Flag, LoaderCircle, Zap, type LucideIcon } from "lucide-react";
import type { Status } from "./types";

export interface Look {
  icon: LucideIcon;
  /** Selected chip / badge: tinted background and coloured border; text stays readable ink. */
  on: string;
  /** Unselected chip: neutral; the icon keeps its colour as a hint. */
  off: string;
  /** Icon colour. */
  tone: string;
}

const OFF = "border-border text-ink-secondary";

export const STATUS_LOOK: Record<Exclude<Status, "decomposed">, Look> = {
  not_started: { icon: CircleDashed, on: "border-status-todo bg-status-todo/15 text-ink", off: OFF, tone: "text-status-todo" },
  in_progress: { icon: LoaderCircle, on: "border-status-doing bg-status-doing/12 text-ink", off: OFF, tone: "text-status-doing" },
  done: { icon: CircleCheck, on: "border-status-done bg-status-done/12 text-ink", off: OFF, tone: "text-status-done" },
  dropped: { icon: CircleX, on: "border-status-dropped bg-status-dropped/12 text-ink", off: OFF, tone: "text-status-dropped" },
};

export const FLAG_LOOK: Record<"important" | "urgent", Look> = {
  important: { icon: Flag, on: "border-flag-important bg-flag-important/12 text-ink", off: OFF, tone: "text-flag-important" },
  urgent: { icon: Zap, on: "border-flag-urgent bg-flag-urgent/12 text-ink", off: OFF, tone: "text-flag-urgent" },
};

export function statusLook(status: Status): Look {
  return STATUS_LOOK[status === "decomposed" ? "done" : status] ?? STATUS_LOOK.not_started;
}

/** The one stroke width for status and flag icons. */
export const LOOK_STROKE = 2;
const LOOK_SIZE = { sm: "h-3.5 w-3.5", md: "h-4 w-4", lg: "h-6 w-6" } as const;

/** A status or flag icon in its colour: sm (dense rows, chips), md (default), lg (the done control on a row). Same stroke always. */
export function LookIcon({ look, size = "md", className }: { look: Look; size?: keyof typeof LOOK_SIZE; className?: string }) {
  return createElement(look.icon, {
    className: [LOOK_SIZE[size], "shrink-0", look.tone, className].filter(Boolean).join(" "),
    strokeWidth: LOOK_STROKE,
    "aria-hidden": true,
  });
}
