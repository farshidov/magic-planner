import { useCallback, useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { Check, ChevronLeft, ChevronRight } from "lucide-react";
import { cn } from "../lib/utils";

export interface CarouselOption {
  key: string;
  label: string;
  description?: string;
}

const faNumber = new Intl.NumberFormat("fa-IR");

/**
 * Horizontal snap carousel used for choosing among suggested options.
 * Only the track scrolls sideways; the app column keeps `overflow-x: hidden`.
 * Cards fire on click (never on pointerdown), so a swipe that scrolls does not select.
 */
export function SelectCarousel({
  options,
  mode,
  value,
  onChange,
  label,
  disabled = false,
  highlightKeys = [],
  testId,
  size = "md",
}: {
  options: CarouselOption[];
  mode: "single" | "multi";
  value: string[];
  onChange: (next: string[]) => void;
  label: string;
  disabled?: boolean;
  highlightKeys?: string[];
  testId?: string;
  /** "sm": compact chips for the bottom tray of the voice chat (no arrows/dots). */
  size?: "md" | "sm";
}) {
  const trackRef = useRef<HTMLDivElement>(null);
  const cardRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const labelId = useId();
  const firstSelected = options.findIndex((option) => value.includes(option.key));
  const [active, setActive] = useState(firstSelected >= 0 ? firstSelected : 0);

  useEffect(() => {
    if (active > options.length - 1) setActive(Math.max(0, options.length - 1));
  }, [active, options.length]);

  // Start on the first selected card so the counter and the visible card agree.
  useEffect(() => {
    if (firstSelected > 0) cardRefs.current[firstSelected]?.scrollIntoView?.({ block: "nearest", inline: "center" });
    // Mount only: later selection changes must not yank the track.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const reveal = useCallback((index: number, focus: boolean) => {
    const card = cardRefs.current[index];
    if (!card) return;
    setActive(index);
    card.scrollIntoView?.({ behavior: "smooth", block: "nearest", inline: "center" });
    if (focus) card.focus({ preventScroll: true });
  }, []);

  // Keep the dot indicator in step with manual swipes.
  const onScroll = () => {
    const track = trackRef.current;
    if (!track) return;
    const box = track.getBoundingClientRect();
    const center = box.left + box.width / 2;
    let best = active;
    let bestDistance = Number.POSITIVE_INFINITY;
    cardRefs.current.forEach((card, index) => {
      if (!card) return;
      const rect = card.getBoundingClientRect();
      const distance = Math.abs(rect.left + rect.width / 2 - center);
      if (distance < bestDistance) { bestDistance = distance; best = index; }
    });
    if (best !== active) setActive(best);
  };

  const toggle = (key: string) => {
    if (disabled) return;
    if (mode === "single") onChange([key]);
    else onChange(value.includes(key) ? value.filter((item) => item !== key) : [...value, key]);
  };

  const isRtl = () => {
    const track = trackRef.current;
    return track ? getComputedStyle(track).direction === "rtl" : true;
  };

  const step = (delta: number, focus = false) => {
    if (!options.length) return;
    const next = Math.min(options.length - 1, Math.max(0, active + delta));
    reveal(next, focus);
    if (mode === "single" && focus && !disabled) onChange([options[next].key]);
  };

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const forward = isRtl() ? "ArrowLeft" : "ArrowRight";
    const backward = isRtl() ? "ArrowRight" : "ArrowLeft";
    if (event.key === forward || event.key === "ArrowDown") { event.preventDefault(); step(1, true); }
    else if (event.key === backward || event.key === "ArrowUp") { event.preventDefault(); step(-1, true); }
    else if (event.key === "Home") { event.preventDefault(); reveal(0, true); }
    else if (event.key === "End") { event.preventDefault(); reveal(options.length - 1, true); }
  };

  if (!options.length) return null;
  const single = mode === "single";
  const compact = size === "sm";
  const tabStop = single ? (firstSelected >= 0 ? firstSelected : 0) : active;

  return (
    <div className={compact ? "space-y-1" : "space-y-2"} data-testid={testId}>
      <div className={cn("flex items-center justify-between gap-2", compact && "sr-only")}>
        <span id={labelId} className="text-sm font-medium text-ink">{label}</span>
        <span className="text-xs text-ink-muted" aria-live="polite">
          {faNumber.format(active + 1)} از {faNumber.format(options.length)}
          {!single && value.length > 0 && <> · {faNumber.format(value.length)} انتخاب</>}
        </span>
      </div>
      <div className="relative">
        <div
          ref={trackRef}
          role={single ? "radiogroup" : "group"}
          aria-labelledby={labelId}
          aria-disabled={disabled || undefined}
          onKeyDown={onKeyDown}
          onScroll={onScroll}
          className={cn("flex snap-x snap-mandatory overflow-x-auto overscroll-x-contain scroll-smooth px-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden", compact ? "gap-2 pb-1" : "gap-3 pb-2")}
        >
          {options.map((option, index) => {
            const selected = value.includes(option.key);
            const highlighted = highlightKeys.includes(option.key);
            return (
              <button
                key={option.key}
                ref={(node) => { cardRefs.current[index] = node; }}
                type="button"
                role={single ? "radio" : undefined}
                aria-checked={single ? selected : undefined}
                aria-pressed={single ? undefined : selected}
                tabIndex={index === tabStop ? 0 : -1}
                disabled={disabled}
                onFocus={() => setActive(index)}
                onClick={() => { setActive(index); toggle(option.key); }}
                className={cn(
                  compact
                    ? "relative flex min-h-11 shrink-0 snap-start items-center gap-1.5 rounded-full border-2 px-4 py-2 touch-manipulation text-start text-sm font-semibold leading-6 transition-colors"
                    : "relative flex min-h-24 w-[72%] shrink-0 snap-center flex-col items-start justify-between gap-2 rounded-2xl border-2 p-4 text-start text-base leading-7 transition-colors",
                  "focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent disabled:opacity-60",
                  selected ? "border-accent bg-accent-soft text-ink" : "border-border bg-surface text-ink hover:border-accent/50",
                  highlighted && "ring-4 ring-accent/40 motion-safe:animate-pulse",
                )}
                data-selected={selected || undefined}
                data-highlighted={highlighted || undefined}
              >
                {compact ? null : <span className="font-semibold">{option.label}</span>}
                {!compact && option.description && <span className="text-sm leading-6 text-ink-secondary">{option.description}</span>}
                {compact ? (
                  selected && <Check aria-hidden className="h-4 w-4 shrink-0 text-accent" />
                ) : (
                  <span
                    aria-hidden
                    className={cn(
                      "absolute end-3 top-3 flex h-6 w-6 items-center justify-center border-2",
                      single ? "rounded-full" : "rounded-md",
                      selected ? "border-accent bg-accent text-accent-ink" : "border-border bg-surface",
                    )}
                  >
                    {selected && <Check className="h-4 w-4" />}
                  </span>
                )}
                {compact && <span>{option.label}</span>}
              </button>
            );
          })}
        </div>
      </div>
      {!compact && options.length > 1 && (
        <div className="flex items-center justify-between gap-2">
          <button type="button" onClick={() => step(-1)} disabled={active === 0} aria-label="گزینهٔ قبلی" className="flex h-11 w-11 items-center justify-center rounded-full border border-border text-ink disabled:opacity-40">
            <ChevronRight className="h-5 w-5 rtl:block ltr:hidden" /><ChevronLeft className="h-5 w-5 rtl:hidden ltr:block" />
          </button>
          <div className="flex items-center gap-1.5" aria-hidden>
            {options.map((option, index) => (
              <span key={option.key} className={cn("h-2 rounded-full transition-all", index === active ? "w-5 bg-accent" : value.includes(option.key) ? "w-2 bg-accent/60" : "w-2 bg-border")} />
            ))}
          </div>
          <button type="button" onClick={() => step(1)} disabled={active === options.length - 1} aria-label="گزینهٔ بعدی" className="flex h-11 w-11 items-center justify-center rounded-full border border-border text-ink disabled:opacity-40">
            <ChevronLeft className="h-5 w-5 rtl:block ltr:hidden" /><ChevronRight className="h-5 w-5 rtl:hidden ltr:block" />
          </button>
        </div>
      )}
    </div>
  );
}
