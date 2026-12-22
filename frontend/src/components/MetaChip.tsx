/**
 * Small labelled chips that keep a row's facts apart: سررسید (calendar), reminder hour (bell) and
 * the parent in the hierarchy (branch). Each kind has its own icon and tint so they never read as one
 * run of text. Used on Today rows and on the assistant's draft card.
 */
import { BellRing, CalendarDays, CornerDownLeft } from "lucide-react";
import { cn } from "../lib/utils";

export type MetaKind = "date" | "late" | "time" | "parent";

const LOOK: Record<MetaKind, { icon: typeof CalendarDays; className: string; label: string }> = {
  date: { icon: CalendarDays, className: "border-border bg-surface-subtle text-ink-secondary", label: "سررسید" },
  late: { icon: CalendarDays, className: "border-danger/40 bg-danger-soft text-danger", label: "سررسید گذشته" },
  time: { icon: BellRing, className: "border-key-result/40 bg-key-result-soft text-key-result", label: "یادآوری" },
  parent: { icon: CornerDownLeft, className: "border-dashed border-border-strong bg-surface text-ink-secondary", label: "زیرمجموعهٔ" },
};

export function MetaChip({ kind, children, className }: { kind: MetaKind; children: string; className?: string }) {
  const look = LOOK[kind];
  const Icon = look.icon;
  return (
    <span
      className={cn("inline-flex max-w-full items-center gap-1 rounded-lg border px-1.5 py-0.5 text-[11px] font-medium leading-5", look.className, className)}
      title={`${look.label}: ${children}`}
      data-meta={kind}
    >
      <Icon className="h-3 w-3 shrink-0" aria-label={look.label} />
      <span className="truncate">{children}</span>
    </span>
  );
}
