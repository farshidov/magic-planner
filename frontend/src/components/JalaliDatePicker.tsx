import { useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { CalendarDays, ChevronLeft, ChevronRight, X } from "lucide-react";
import { cn } from "../lib/utils";
import {
  faDigits,
  JALALI_MONTHS,
  JALALI_WEEK,
  addDaysIso,
  formatJalaliShort,
  fridayThisWeekIso,
  isoToJalaliPretty,
  isoToJalaliTuple,
  jalaliMonthCells,
} from "../jalali";
import { Sheet } from "./Sheet";

interface Props {
  value: string | null;
  pretty?: string | null;
  todayIso: string;
  onChange: (gregorianIso: string | null) => void;
  optional?: boolean;
  label?: string;
  /** Sheet heading, e.g. "سررسید". */
  title?: string;
}

/** Long Persian weekday of an ISO date ("سه‌شنبه"). */
export function weekdayName(iso: string): string {
  const [y, m, d] = iso.split("-").map(Number);
  try {
    return new Intl.DateTimeFormat("fa-IR", { weekday: "long", timeZone: "UTC" }).format(new Date(Date.UTC(y, m - 1, d, 12)));
  } catch {
    return "";
  }
}

/** The shortcuts a planner reaches for; "end of week" is skipped when it is today or tomorrow. */
export function dateShortcuts(todayIso: string): Array<{ label: string; iso: string }> {
  const tomorrow = addDaysIso(todayIso, 1);
  const friday = fridayThisWeekIso(todayIso);
  const rows = [
    { label: "امروز", iso: todayIso },
    { label: "فردا", iso: tomorrow },
  ];
  if (friday !== todayIso && friday !== tomorrow) rows.push({ label: "آخر هفته", iso: friday });
  rows.push({ label: "هفتهٔ بعد", iso: addDaysIso(todayIso, 7) });
  return rows;
}

export function JalaliDatePicker({ value, pretty, todayIso, onChange, optional = false, label: customLabel, title }: Props) {
  const [open, setOpen] = useState(false);
  const start = (value ? isoToJalaliTuple(value) : null) ?? isoToJalaliTuple(todayIso) ?? [1405, 1, 1];
  const [jy, setJy] = useState(start[0]);
  const [jm, setJm] = useState(start[1]);
  const today = isoToJalaliTuple(todayIso);

  const cells = useMemo(() => jalaliMonthCells(jy, jm), [jy, jm]);
  const displayLabel = faDigits(pretty || (value ? isoToJalaliPretty(value) : customLabel || "انتخاب تاریخ"));
  const onTodayMonth = today ? today[0] === jy && today[1] === jm : true;

  const show = () => {
    const at = (value ? isoToJalaliTuple(value) : null) ?? today;
    if (at) {
      setJy(at[0]);
      setJm(at[1]);
    }
    setOpen(true);
  };
  const shift = (delta: number) => {
    const index = jy * 12 + (jm - 1) + delta;
    setJy(Math.floor(index / 12));
    setJm((index % 12) + 1);
  };
  const pick = (iso: string | null) => {
    onChange(iso);
    setOpen(false);
  };

  return (
    <div className="flex items-center gap-2">
      <button
        type="button"
        onClick={show}
        className="flex-1 min-w-0 min-h-[44px] px-3.5 py-2.5 rounded-xl border border-border bg-surface hover:border-border-strong text-sm flex items-center gap-2 transition-colors text-right"
      >
        <CalendarDays className="w-4 h-4 text-ink-muted shrink-0" aria-hidden />
        <span className={value ? "text-ink font-medium truncate" : "text-ink-muted truncate"}>{displayLabel}</span>
      </button>

      {optional && value && (
        <button
          type="button"
          onClick={() => onChange(null)}
          aria-label="پاک‌کردن تاریخ"
          className="min-h-[44px] min-w-[44px] flex items-center justify-center rounded-xl border border-border bg-surface hover:bg-surface-subtle text-ink-secondary transition-colors shrink-0"
        >
          <X className="w-4 h-4" />
        </button>
      )}

      {createPortal(
        <Sheet
          open={open}
          onClose={() => setOpen(false)}
          title={title || customLabel || "انتخاب تاریخ"}
          subtitle={value ? `الان: ${faDigits(isoToJalaliPretty(value))}` : undefined}
          zIndexClass="z-[60]"
          testId="date-sheet"
          footer={optional && value ? (
            <button type="button" onClick={() => pick(null)} className="min-h-[48px] w-full rounded-xl text-sm font-medium text-danger hover:bg-danger-soft/40">
              بدون تاریخ
            </button>
          ) : undefined}
        >
          <div className="grid grid-cols-2 gap-2">
            {dateShortcuts(todayIso).map((shortcut) => (
              <button
                key={shortcut.label}
                type="button"
                onClick={() => pick(shortcut.iso)}
                aria-pressed={value === shortcut.iso}
                className={cn(
                  "flex min-h-[56px] flex-col items-start justify-center rounded-2xl border px-3 text-right transition-colors active:scale-[0.98] [&:last-child:nth-child(odd)]:col-span-2",
                  value === shortcut.iso ? "border-accent bg-accent-soft" : "border-border bg-surface hover:border-accent/60",
                )}
              >
                <span className="text-sm font-semibold text-ink">{shortcut.label}</span>
                <span className="text-xs text-ink-muted">{weekdayName(shortcut.iso)} · {faDigits(formatJalaliShort(shortcut.iso))}</span>
              </button>
            ))}
          </div>

          <div className="rounded-2xl bg-surface-subtle p-3">
            <div className="mb-2 flex items-center justify-between">
              <button type="button" onClick={() => shift(-1)} aria-label="ماه قبل"
                className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded-xl text-ink-secondary hover:bg-surface">
                <ChevronRight className="h-5 w-5" />
              </button>
              <div className="text-center">
                <p className="text-base font-bold text-ink">{JALALI_MONTHS[jm - 1]} {faDigits(String(jy))}</p>
                {!onTodayMonth && (
                  <button type="button" onClick={() => today && (setJy(today[0]), setJm(today[1]))} className="text-xs font-medium text-accent">
                    برگشت به امروز
                  </button>
                )}
              </div>
              <button type="button" onClick={() => shift(1)} aria-label="ماه بعد"
                className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded-xl text-ink-secondary hover:bg-surface">
                <ChevronLeft className="h-5 w-5" />
              </button>
            </div>

            <div className="grid grid-cols-7 gap-1 text-center" aria-hidden>
              {JALALI_WEEK.map((day) => (
                <div key={day} className="py-1 text-xs font-medium text-ink-muted">{day}</div>
              ))}
            </div>

            <div className="grid grid-cols-7 gap-1" role="grid" aria-label={`${JALALI_MONTHS[jm - 1]} ${faDigits(String(jy))}`}>
              {cells.map((cell, index) =>
                cell ? (
                  <button
                    type="button"
                    key={cell.gregorian}
                    onClick={() => pick(cell.gregorian)}
                    aria-label={faDigits(isoToJalaliPretty(cell.gregorian))}
                    aria-current={cell.gregorian === todayIso ? "date" : undefined}
                    aria-pressed={value === cell.gregorian}
                    className={cn(
                      "aspect-square min-h-[44px] rounded-xl text-sm tabular-nums transition-colors",
                      value === cell.gregorian
                        ? "bg-accent font-bold text-accent-ink"
                        : cell.gregorian === todayIso
                          ? "bg-surface font-bold text-accent ring-2 ring-inset ring-accent"
                          : cell.gregorian < todayIso
                            ? "text-ink-muted hover:bg-surface"
                            : "bg-surface text-ink hover:bg-accent-soft",
                    )}
                  >
                    {faDigits(String(cell.day))}
                  </button>
                ) : (
                  <div key={`e-${index}`} />
                ),
              )}
            </div>
          </div>
        </Sheet>,
        document.body,
      )}
    </div>
  );
}

export const JalaliDatePickerField = JalaliDatePicker;
