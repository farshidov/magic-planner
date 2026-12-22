import React from 'react';
import { Check, Clock, CloudOff, Pin, Repeat } from 'lucide-react';
import type { WorkItem } from '../types';
import { OKR_LABEL, RECURRENCE_LABEL } from '../types';
import { formatJalaliShort } from '../jalali';
import { reminderDisplay, reminderLabel } from '../reminderDisplay';

interface TaskRowProps {
  item: WorkItem;
  todayIso: string;
  parentTitle?: string | null;
  onToggleDone: (item: WorkItem) => void;
  onOpenDetails: (item: WorkItem) => void;
}

export function TaskRow({
  item,
  todayIso,
  parentTitle,
  onToggleDone,
  onOpenDetails,
}: TaskRowProps) {
  const isDone = item.status === 'done';
  const isOverdue = Boolean(item.due_on && item.due_on < todayIso && !isDone);
  const remind = reminderDisplay(item);
  const remindDisplay = remind ? reminderLabel(remind) : null;
  const isDeferred = Boolean(item.defer_on && item.defer_on > todayIso);
  const isPending = Boolean((item as { _local_pending?: boolean })._local_pending);

  const metaParts: React.ReactNode[] = [];

  if (isPending) {
    metaParts.push(
      <span key="pending" className="inline-flex items-center gap-1 text-warning font-medium">
        <CloudOff className="w-3.5 h-3.5" />
        در انتظار همگام‌سازی (آفلاین)
      </span>,
    );
  }

  if (isOverdue && item.due_on) {
    metaParts.push(
      <span key="overdue" className="text-danger font-medium">
        عقب‌افتاده · {formatJalaliShort(item.due_on)}
      </span>,
    );
  } else if (item.due_on && item.due_on !== todayIso) {
    metaParts.push(
      <span key="due">{formatJalaliShort(item.due_on)}</span>,
    );
  }

  if (remindDisplay) {
    metaParts.push(
      <span key="time" className="inline-flex items-center gap-1 text-ink-secondary">
        <Clock className="w-3.5 h-3.5 text-ink-muted" />
        <span dir="ltr" className="font-mono tabular-nums">
          {remindDisplay}
        </span>
      </span>,
    );
  }

  if (item.recurrence && item.recurrence !== 'none') {
    metaParts.push(
      <span key="rec" className="inline-flex items-center gap-1">
        <Repeat className="w-3.5 h-3.5 text-ink-muted" />
        {RECURRENCE_LABEL[item.recurrence] || item.recurrence}
      </span>,
    );
  }

  if (isDeferred && item.defer_on) {
    metaParts.push(
      <span key="defer" className="text-ink-muted">
        معطل تا {formatJalaliShort(item.defer_on)}
      </span>,
    );
  }

  if (item.okr_level && item.okr_level !== 'task') {
    metaParts.push(
      <span key="lvl" className="text-accent font-medium">
        {OKR_LABEL[item.okr_level] || item.okr_level}
      </span>,
    );
  }

  if (parentTitle) {
    metaParts.push(
      <span key="parent" className="truncate max-w-[180px]">
        زیرمجموعهٔ {parentTitle}
      </span>,
    );
  }

  return (
    <div
      data-testid={`task-row-${item.id}`}
      className={`group flex items-start gap-2.5 px-3 py-2.5 rounded-2xl border transition-colors ${
        isPending
          ? 'bg-warning-soft/30 border-warning/30'
          : isDone
            ? 'bg-surface-subtle/60 border-border/70'
            : 'bg-surface border-border hover:border-border-strong'
      }`}
    >
      {/* >= 44x44 touch target for quick completion */}
      <button
        type="button"
        onClick={() => onToggleDone(item)}
        disabled={isPending}
        aria-label={isDone ? `بازگرداندن «${item.title}»` : `تکمیل «${item.title}»`}
        aria-pressed={isDone}
        className="min-h-[44px] min-w-[44px] -my-1 -mr-1.5 flex items-center justify-center rounded-xl shrink-0 disabled:opacity-40"
      >
        <span
          className={`w-6 h-6 rounded-full border-2 flex items-center justify-center transition-colors ${
            isDone
              ? 'bg-accent border-accent text-accent-ink'
              : isOverdue
                ? 'border-danger/70 group-hover:border-danger'
                : 'border-border-strong group-hover:border-accent'
          }`}
        >
          {isDone && <Check className="w-3.5 h-3.5 stroke-[2.5]" />}
        </span>
      </button>

      {/* Main row button opens ItemSheet */}
      <button
        type="button"
        onClick={() => onOpenDetails(item)}
        className="flex-1 min-w-0 flex flex-col items-stretch text-right py-1 focus-visible:rounded-lg"
      >
        <div className="flex items-start justify-between gap-2">
          <span
            className={`text-[15px] leading-snug font-medium break-words ${
              isDone ? 'line-through text-ink-muted' : 'text-ink'
            }`}
          >
            {item.title}
          </span>
          {Boolean(item.user_pin_rank) && !isDone && (
            <Pin
              aria-label="سنجاق‌شده"
              className="w-4 h-4 text-accent shrink-0 mt-0.5"
            />
          )}
        </div>

        {/* Unboxed zero-pill metadata with subtle middot separators */}
        {metaParts.length > 0 && (
          <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-ink-muted">
            {metaParts.map((part, i) => (
              <React.Fragment key={i}>
                {i > 0 && <span aria-hidden="true">·</span>}
                {part}
              </React.Fragment>
            ))}
          </div>
        )}
      </button>
    </div>
  );
}
