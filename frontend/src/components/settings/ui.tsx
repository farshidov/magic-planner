import type { ReactNode } from "react";
import { ChevronLeft } from "lucide-react";
import { cn } from "../../lib/utils";

/** A titled block of rows, separated by hairlines (one card per topic). */
export function Group({ title, hint, children }: { title?: string; hint?: ReactNode; children: ReactNode }) {
  return (
    <section className="space-y-1.5">
      {title && <h4 className="px-1 text-xs font-semibold text-ink-muted">{title}</h4>}
      <div className="divide-y divide-border overflow-hidden rounded-2xl border border-border bg-surface">{children}</div>
      {hint && <p className="px-1 text-[11px] leading-5 text-ink-muted">{hint}</p>}
    </section>
  );
}

/** One line: label (and optional sub line) on the start side; a value, control or chevron on the end. */
export function Row({
  label,
  sub,
  value,
  onClick,
  control,
  danger,
  children,
}: {
  label: ReactNode;
  sub?: ReactNode;
  value?: ReactNode;
  onClick?: () => void;
  control?: ReactNode;
  danger?: boolean;
  children?: ReactNode;
}) {
  const body = (
    <>
      <span className="min-w-0 flex-1">
        <span className={cn("block text-sm font-medium", danger ? "text-danger" : "text-ink")}>{label}</span>
        {sub && <span className="mt-0.5 block text-xs leading-5 text-ink-muted">{sub}</span>}
      </span>
      {value !== undefined && <span className="shrink-0 text-sm text-ink-secondary">{value}</span>}
      {control}
      {onClick && !control && <ChevronLeft className="h-4 w-4 shrink-0 text-ink-muted" aria-hidden />}
    </>
  );
  return (
    <div>
      {onClick && !control ? (
        <button type="button" onClick={onClick} className="flex min-h-[52px] w-full items-center gap-3 px-4 py-2.5 text-start hover:bg-surface-subtle">
          {body}
        </button>
      ) : (
        <div className="flex min-h-[52px] items-center gap-3 px-4 py-2.5">{body}</div>
      )}
      {children && <div className="px-4 pb-3">{children}</div>}
    </div>
  );
}

export function Switch({ checked, onChange, label, disabled }: { checked: boolean; onChange: (next: boolean) => void; label: string; disabled?: boolean }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className="flex h-11 w-14 shrink-0 items-center justify-center disabled:opacity-50"
    >
      <span aria-hidden className={cn("relative block h-7 w-12 rounded-full transition-colors", checked ? "bg-accent" : "bg-border-strong")}>
        <span className={cn("absolute top-0.5 block h-6 w-6 rounded-full bg-white shadow-sm transition-[inset-inline-start]", checked ? "start-[1.375rem]" : "start-0.5")} />
      </span>
    </button>
  );
}

/** A small set of choices as one pill row (2–4 options). */
export function Segmented<T extends string | number>({
  options,
  value,
  onChange,
  label,
  disabled,
}: {
  options: Array<{ value: T; label: string }>;
  value: T;
  onChange: (next: T) => void;
  label: string;
  disabled?: boolean;
}) {
  return (
    <div role="radiogroup" aria-label={label} className="flex gap-1 rounded-xl bg-surface-subtle p-1">
      {options.map((option) => {
        const on = option.value === value;
        return (
          <button
            key={String(option.value)}
            type="button"
            role="radio"
            aria-checked={on}
            disabled={disabled}
            onClick={() => !on && onChange(option.value)}
            className={cn(
              "min-h-10 flex-1 rounded-lg px-2 text-xs font-semibold transition-colors disabled:opacity-50",
              on ? "bg-surface text-ink shadow-sm" : "text-ink-secondary hover:text-ink",
            )}
          >
            {option.label}
          </button>
        );
      })}
    </div>
  );
}

/** A tappable time value, e.g. "۰۸:۰۰". */
export function TimeChip({ value, onClick, label, disabled }: { value: string; onClick: () => void; label: string; disabled?: boolean }) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      aria-label={label}
      className="min-h-10 shrink-0 rounded-xl bg-surface-subtle px-3 text-sm font-semibold tabular-nums text-ink hover:bg-accent-soft disabled:opacity-40"
      dir="ltr"
    >
      {value}
    </button>
  );
}
