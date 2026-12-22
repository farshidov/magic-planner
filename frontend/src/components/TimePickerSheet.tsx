import { useEffect, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { BellOff, ChevronDown, Clock, Moon, Sun, Sunrise, Sunset, X } from 'lucide-react';
import { cn } from '../lib/utils';
import { faDigits, formatTimeHm } from '../jalali';
import { DAY_PARTS, HOUR_CHOICES, MINUTE_CHOICES, defaultDraft, minutesNow, relativeOptions, toMinutes } from '../pickerTimes';
import { Sheet } from './Sheet';

interface TimeSheetProps {
  open: boolean;
  onClose: () => void;
  title: string;
  value: string | null;
  onChange: (next: string | null) => void;
  /** The time is for today: offer "in 30 minutes" and grey out hours already gone. */
  relative?: boolean;
  /** Offer a clear button in the footer, with this label. */
  clearLabel?: string;
  context?: string;
  note?: ReactNode;
  testId?: string;
}

const PART_ICONS = [Sunrise, Sun, Sunset, Moon];

function TimePart({ label, value, options, change }: {
  label: string; value: string; options: string[]; change: (v: string) => void;
}) {
  return (
    <label className="relative flex min-w-0 flex-col items-center gap-1">
      <span className="text-xs font-medium text-ink-secondary">{label}</span>
      <select aria-label={label} value={value} onChange={(e) => change(e.target.value)}
        className="h-16 w-full appearance-none rounded-2xl border border-border bg-surface pl-2 pr-6 text-center text-3xl font-bold tabular-nums text-ink focus:ring-2 focus:ring-accent">
        {options.map((v) => <option key={v} value={v}>{faDigits(v)}</option>)}
      </select>
      <ChevronDown size={16} aria-hidden className="pointer-events-none absolute bottom-6 right-2 text-accent" />
    </label>
  );
}

export function TimeSheet({ open, onClose, title, value, onChange, relative = false, clearLabel, context, note, testId }: TimeSheetProps) {
  const current = formatTimeHm(value);
  const [now, setNow] = useState(() => minutesNow());
  const [hour, setHour] = useState('09');
  const [minute, setMinute] = useState('00');

  useEffect(() => {
    if (!open) return;
    const at = minutesNow();
    setNow(at);
    const [h, m] = (current || defaultDraft(at)).split(':');
    setHour(h);
    setMinute(m);
    if (!relative) return;
    const timer = window.setInterval(() => setNow(minutesNow()), 15000);
    return () => window.clearInterval(timer);
  }, [open, current, relative]);

  const pick = (next: string | null) => {
    if (relative && next && (toMinutes(next) ?? 0) <= minutesNow()) {
      setNow(minutesNow());
      return;
    }
    onChange(next);
    onClose();
  };
  const isPast = (hm: string) => relative && (toMinutes(hm) ?? 0) <= now;
  const draft = `${hour}:${minute}`;

  const quick = relative ? relativeOptions(now) : [];

  return createPortal(
    <Sheet open={open} onClose={onClose} title={title} subtitle={context} zIndexClass="z-[60]" testId={testId}
      footer={
        <div className="flex items-center gap-2">
          {clearLabel && current && (
            <button type="button" onClick={() => pick(null)}
              className="flex min-h-12 items-center gap-1 rounded-xl px-2 text-xs font-medium text-danger hover:bg-danger-soft">
              <BellOff size={16} aria-hidden />{clearLabel}
            </button>
          )}
          <button type="button" disabled={isPast(draft)} onClick={() => pick(draft)}
            className="min-h-12 flex-1 rounded-xl bg-accent px-2 text-sm font-bold text-accent-ink hover:bg-accent-hover disabled:opacity-40">
            تنظیم ساعت <span dir="ltr" className="tabular-nums">{faDigits(draft)}</span>
          </button>
        </div>
      }>
      {note}
      <section className="rounded-2xl bg-accent-soft p-4" aria-label="ساعت دلخواه">
        <div dir="ltr" className="mx-auto grid max-w-64 grid-cols-[1fr_auto_1fr] items-end gap-3">
          <TimePart label="ساعت" value={hour} change={setHour} options={HOUR_CHOICES} />
          <span aria-hidden className="pb-4 text-2xl font-bold text-accent">:</span>
          <TimePart label="دقیقه" value={minute} change={setMinute} options={MINUTE_CHOICES} />
        </div>
        {isPast(draft) && <p role="alert" className="mt-3 text-center text-xs text-ink">برای امروز ساعت دیرتری انتخاب کنید.</p>}
      </section>
      {quick.length > 0 && (
        <div className="grid grid-cols-2 gap-2" role="group" aria-label="به زودی">
          {quick.map((option) => (
            <button key={option.label} type="button" onClick={() => pick(option.value)}
              className="flex min-h-12 items-center justify-between gap-1 rounded-xl border border-border px-2 text-xs font-semibold text-ink hover:bg-accent-soft">
              {option.label}
              <span dir="ltr" className="font-medium tabular-nums text-accent">{faDigits(option.value)}</span>
            </button>
          ))}
        </div>
      )}
      {DAY_PARTS.some((part) => !isPast(part.value)) && (
        <div className="flex gap-2" role="group" aria-label="بخش‌های روز">
          {DAY_PARTS.map((part, index) => {
            if (isPast(part.value)) return null;
            const Icon = PART_ICONS[index];
            return (
              <button key={part.value} type="button" onClick={() => pick(part.value)} aria-pressed={current === part.value}
                className="flex flex-1 flex-col items-center gap-1 rounded-xl bg-surface-subtle py-2.5 text-xs font-medium text-ink hover:bg-accent-soft aria-pressed:ring-1 aria-pressed:ring-accent">
                <Icon size={18} className="text-accent" aria-hidden />
                {part.label}
                <span dir="ltr" className="tabular-nums text-ink-secondary">{faDigits(part.value)}</span>
              </button>
            );
          })}
        </div>
      )}
    </Sheet>,
    document.body,
  );
}

interface TimePickerFieldProps {
  id: string;
  label: string;
  value: string | null;
  onChange: (next: string | null) => void;
  required?: boolean;
  optionalHint?: string;
  error?: string | null;
  disabled?: boolean;
  /** The time is for today (offers "in 30 minutes"). */
  relative?: boolean;
}

export function TimePickerField({
  id,
  label,
  value,
  onChange,
  required = false,
  optionalHint,
  error,
  disabled = false,
  relative = false,
}: TimePickerFieldProps) {
  const [open, setOpen] = useState(false);
  const displayValue = formatTimeHm(value);

  return (
    <div className="space-y-1.5">
      <label htmlFor={id} className="block text-sm font-medium text-ink">
        {label}
        {required ? (
          <span className="text-danger mr-1">*</span>
        ) : (
          <span className="text-xs font-normal text-ink-muted mr-1.5">{optionalHint ?? '(اختیاری)'}</span>
        )}
      </label>

      <div className="flex items-center gap-2">
        <button
          id={id}
          type="button"
          disabled={disabled}
          onClick={() => setOpen(true)}
          aria-label={`${label}: ${displayValue ? faDigits(displayValue) : 'تنظیم نشده'}`}
          className={cn('flex-1 min-h-[44px] px-3.5 py-2.5 rounded-xl border text-sm flex items-center gap-2 transition-colors disabled:opacity-50',
            error ? 'border-danger bg-danger-soft/30 text-ink' : 'border-border bg-surface hover:border-border-strong text-ink')}
        >
          <Clock className="w-4 h-4 text-ink-muted shrink-0" aria-hidden />
          {displayValue ? (
            <span dir="ltr" className="tabular-nums font-medium text-ink">{faDigits(displayValue)}</span>
          ) : (
            <span className="text-ink-muted">انتخاب ساعت</span>
          )}
        </button>

        {!required && displayValue && !disabled && (
          <button
            type="button"
            onClick={() => onChange(null)}
            aria-label={`پاک‌کردن ${label}`}
            className="min-h-[44px] min-w-[44px] flex items-center justify-center rounded-xl border border-border bg-surface hover:bg-surface-subtle text-ink-secondary transition-colors shrink-0"
          >
            <X className="w-4 h-4" />
          </button>
        )}
      </div>

      {error && <p role="alert" className="text-xs text-danger">{error}</p>}

      <TimeSheet open={open} onClose={() => setOpen(false)} title={label} value={value} onChange={onChange}
        relative={relative} clearLabel={required ? undefined : 'پاک‌کردن'} testId={`time-sheet-${id}`} />
    </div>
  );
}
