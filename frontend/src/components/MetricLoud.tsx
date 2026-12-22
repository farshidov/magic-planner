import { useEffect, useRef, useState } from "react";
import { metricCaption } from "../copy";
import type { WorkItem } from "../types";
import { cn } from "../lib/utils";

const numberFa = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 12 });

export function MetricLoud({
  item,
  onMetric,
  compact,
  caption,
}: {
  item: WorkItem;
  onMetric: (id: string, n: number) => void;
  compact?: boolean;
  caption?: string;
}) {
  const [shown, setShown] = useState(item.metric_current ?? 0);
  const timer = useRef<number | null>(null);

  useEffect(() => {
    setShown(item.metric_current ?? 0);
  }, [item.metric_current, item.id]);

  const bump = (delta: number) => {
    setShown((cur) => {
      const next = Math.max(0, cur + delta);
      if (timer.current) window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => onMetric(item.id, next), 400);
      return next;
    });
  };

  return (
    <div
      className={cn(
        "flex w-full flex-wrap items-center justify-between gap-2 bg-surface-subtle border border-border rounded-xl p-1.5",
        !compact && "p-3"
      )}
    >
      {!compact && (
        <div className="min-w-0 text-right [overflow-wrap:anywhere]">
          <p className="text-xs text-ink-muted">
            {caption || metricCaption(item.okr_level)} {item.metric_target == null ? "—" : numberFa.format(item.metric_target)} {item.metric_unit}
          </p>
          <p className="text-base font-bold text-ink">فعلی</p>
        </div>
      )}
      <div className={cn("flex min-w-0 items-center gap-1.5", compact && "w-full justify-between")}>
        <button
          type="button"
          onClick={() => bump(-1)}
          aria-label="کاهش یک واحد"
          className="w-8 h-8 shrink-0 rounded-lg bg-surface border border-border text-ink hover:bg-surface-subtle font-bold flex items-center justify-center transition-colors"
        >
          −
        </button>
        <span className="min-w-0 px-1 text-center font-bold text-ink tabular-nums [overflow-wrap:anywhere]">
          <span className="sr-only">فعلی </span>{numberFa.format(shown)}
          {compact && (
            <span className="text-xs font-medium text-ink-secondary">
              {item.metric_target == null ? " · هدف تعیین نشده" : ` از ${numberFa.format(item.metric_target)}`} {item.metric_unit}
            </span>
          )}
        </span>
        <button
          type="button"
          onClick={() => bump(1)}
          aria-label="افزایش یک واحد"
          className="w-8 h-8 shrink-0 rounded-lg bg-accent text-accent-ink hover:bg-accent-hover font-bold flex items-center justify-center transition-colors"
        >
          +
        </button>
      </div>
    </div>
  );
}
