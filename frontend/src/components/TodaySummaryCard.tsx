import { useId, useState } from "react";
import { CheckCheck, ClockAlert, PanelTopClose, PanelTopOpen } from "lucide-react";
import type { TodaySummary } from "../types";
import { cn } from "../lib/utils";

const fa = (n: number) => new Intl.NumberFormat("fa-IR").format(n);
const COMPACT_KEY = "wg.today.compact";

function readCompact(): boolean {
  try { return window.localStorage.getItem(COMPACT_KEY) === "1"; } catch { return false; }
}

/** Decorative evening landscape (ported from the 0.12 design). IDs are per instance. */
function Scene() {
  const uid = useId().replace(/:/g, "");
  const sky = `sky-${uid}`, ridge = `ridge-${uid}`, pine = `pine-${uid}`;
  return (
    <svg className="absolute inset-0 -z-10 h-full w-full" viewBox="0 0 360 160" preserveAspectRatio="none" aria-hidden="true" focusable="false">
      <defs>
        <linearGradient id={sky} x2="0.9" y2="1"><stop stopColor="#113d35" /><stop offset="1" stopColor="#23785c" /></linearGradient>
        <linearGradient id={ridge} x2="1" y2="0"><stop stopColor="#70bc92" /><stop offset="1" stopColor="#257657" /></linearGradient>
      </defs>
      <path fill={`url(#${sky})`} d="M0 0h360v160H0z" />
      <g fill="#c7edce">
        <circle cx="87" cy="13" r="1.1" /><circle cx="66" cy="27" r="1.3" /><circle cx="92" cy="60" r="1" /><circle cx="122" cy="13" r="1" />
        <path d="M74 43l1.5 4 4 1.5-4 1.4L74 54l-1.6-4.1-4-1.4 4-1.5z" />
      </g>
      <circle fill="#ffda94" cx="47" cy="99" r="23" />
      <circle fill="none" stroke="#fddc97" opacity=".28" cx="47" cy="99" r="30" />
      <path fill="#388566" d="M0 114 32 102 66 109 110 86 165 118 201 131 243 125 311 137 360 112V160H0Z" />
      <path fill={`url(#${ridge})`} d="M0 108Q20 96 37 105T83 118L109 115 147 130 185 144 202 160H0Z" />
      <path fill="#1d5e4d" d="M0 113Q62 142 122 119T242 142L284 160H0Z" />
      <path fill="#0c4237" d="M0 144Q65 116 135 137T254 146Q321 120 360 131V160H0Z" />
      <path d="M107 160C160 143 37 145 77 132Q90 128 87 126Q99 129 84 134C62 140 172 141 134 160Z" fill="#9ad6a4" />
      <g fill="#0a3b32">
        <path id={pine} d="M15 140v-4h-6l4-7h-3l4-6h-2l4-9 4 9h-2l4 6h-3l4 7h-6v4z" />
        <use href={`#${pine}`} x="11" y="1" />
        <use href={`#${pine}`} transform="translate(24 43) scale(.67)" />
        <use href={`#${pine}`} x="317" y="-6" />
        <use href={`#${pine}`} x="328" y="-13" />
        <use href={`#${pine}`} x="301" y="1" />
      </g>
    </svg>
  );
}

/** One arc per task up to 24, then a continuous arc. */
export function ProgressRing({ done, total, compact }: { done: number; total: number; compact?: boolean }) {
  const n = Math.max(total, 1);
  const pct = total ? Math.round((done / total) * 100) : 0;
  const len = (2 * Math.PI * 42) / n;
  return (
    <div
      className={cn("relative grid shrink-0 place-items-center", compact ? "w-[62px]" : "w-[88px]")}
      role="progressbar"
      aria-label="پیشرفت امروز"
      aria-valuemin={0}
      aria-valuemax={total || 1}
      aria-valuenow={done}
      aria-valuetext={`${fa(done)} از ${fa(total)}`}
    >
      <svg viewBox="0 0 100 100" fill="none" strokeWidth="8" className="col-start-1 row-start-1 w-full -rotate-90" aria-hidden="true">
        {n <= 24 ? (
          Array.from({ length: n }, (_, i) => (
            <circle key={i} className="wg-ring-arc" cx="50" cy="50" r="42"
              stroke={i < done ? "var(--color-hero-done)" : "#ffffff41"}
              strokeDasharray={`${Math.max(len - 4, 1)} 300`} strokeDashoffset={-len * i - 2} />
          ))
        ) : (
          <>
            <circle cx="50" cy="50" r="42" stroke="#ffffff41" />
            <circle cx="50" cy="50" r="42" stroke="var(--color-hero-done)" pathLength={100} strokeDasharray={`${pct} 100`} />
          </>
        )}
      </svg>
      <div className="col-start-1 row-start-1 text-center">
        <strong className={cn("block font-extrabold leading-normal tabular-nums", compact ? "text-base" : "text-[22px]")}>{fa(pct)}٪</strong>
        {!compact && <span className="block text-[11px] text-[#e0f6e8]">انجام شده</span>}
      </div>
    </div>
  );
}

export function TodaySummaryCard({ summary, onOpenDone }: { summary: TodaySummary; onOpenDone?: () => void }) {
  const [compact, setCompact] = useState(readCompact);
  const toggle = () => {
    const next = !compact;
    setCompact(next);
    try { window.localStorage.setItem(COMPACT_KEY, next ? "1" : "0"); } catch { /* private mode */ }
  };
  const { done, total, overdue } = summary;
  // No work at all: a neutral line, never a 0% ring.
  if (total === 0) return null;
  const label = `پیشرفت امروز، ${fa(done)} از ${fa(total)} کار${overdue ? `، ${fa(overdue)} کار عقب‌افتاده` : ""}`;
  return (
    <section aria-label={label} className="relative">
      <button
        type="button"
        onClick={onOpenDone}
        disabled={!onOpenDone}
        className="relative isolate block w-full overflow-hidden rounded-[21px] bg-hero text-start text-hero-ink"
      >
        {!compact && <Scene />}
        <div className={cn("flex items-center", compact ? "gap-3 px-3.5 py-2.5" : "gap-3 px-3.5 pb-9 pt-3.5")}>
          <ProgressRing done={done} total={total} compact={compact} />
          <div className="min-w-0">
            {!compact && <small className="block text-xs text-[#dbf3e5]">پیشرفت امروز</small>}
            <p className="whitespace-nowrap text-[17px] font-bold leading-relaxed">{fa(done)} از {fa(total)} کار</p>
            <span className={cn("flex items-center gap-1 text-xs font-semibold text-[#ffc198]", !compact && "mt-1")}>
              {overdue ? <ClockAlert className="h-3.5 w-3.5" aria-hidden /> : <CheckCheck className="h-3.5 w-3.5" aria-hidden />}
              {overdue ? `${fa(overdue)} کار عقب‌افتاده` : "کار عقب‌افتاده ندارید"}
            </span>
          </div>
        </div>
      </button>
      <button
        type="button"
        onClick={toggle}
        aria-label={compact ? "نمای کامل" : "نمای فشرده"}
        title={compact ? "نمای کامل" : "نمای فشرده"}
        className="absolute bottom-1 end-1 grid min-h-[44px] min-w-[44px] place-items-center rounded-xl text-hero-ink/90 hover:bg-white/15"
      >
        {compact ? <PanelTopOpen className="h-4 w-4" /> : <PanelTopClose className="h-4 w-4" />}
      </button>
    </section>
  );
}
