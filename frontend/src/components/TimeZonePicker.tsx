import { useEffect, useId, useMemo, useState } from "react";
import { Check, Search, Smartphone } from "lucide-react";
import { cn } from "../lib/utils";
import { allTimeZones, deviceTimeZone, searchTimeZones, zoneClock, zoneLabel, zoneOffsetLabel } from "../timezone";

/** Pick any IANA zone: search by Persian name, city or id; each row shows its offset and current time. */
export function TimeZonePicker({ value, onChange }: { value: string; onChange: (zone: string) => void }) {
  const [query, setQuery] = useState("");
  const [now, setNow] = useState(() => new Date());
  const zones = useMemo(() => allTimeZones(), []);
  const device = useMemo(() => deviceTimeZone(), []);
  const results = useMemo(() => searchTimeZones(query, zones), [query, zones]);
  const listId = useId();

  // Keep the clocks honest while the picker is open.
  useEffect(() => {
    const timer = window.setInterval(() => setNow(new Date()), 30_000);
    return () => window.clearInterval(timer);
  }, []);

  return (
    <div className="space-y-2.5">
      <div className="flex items-center justify-between gap-3 rounded-xl border border-accent/50 bg-surface px-3 py-2.5" data-testid="timezone-current">
        <div className="min-w-0">
          <p className="truncate text-sm font-bold text-ink">{zoneLabel(value)}</p>
          <p className="truncate text-[11px] text-ink-muted" dir="ltr">{value} · {zoneOffsetLabel(value, now)}</p>
        </div>
        <span className="shrink-0 text-lg font-bold tabular-nums text-ink" aria-label="ساعت الان در این منطقه">{zoneClock(value, now)}</span>
      </div>

      {device && device !== value && (
        <button type="button" onClick={() => onChange(device)}
          className="flex min-h-11 w-full items-center gap-2 rounded-xl border border-border px-3 text-start text-xs font-semibold text-ink hover:bg-surface-subtle">
          <Smartphone className="h-4 w-4 shrink-0 text-accent" aria-hidden />
          <span className="min-w-0 flex-1 truncate">منطقهٔ این گوشی: {zoneLabel(device)} ({zoneClock(device, now)})</span>
          <span className="shrink-0 text-accent">انتخاب</span>
        </button>
      )}

      <label className="relative block">
        <span className="sr-only">جستجوی شهر یا منطقهٔ زمانی</span>
        <Search className="pointer-events-none absolute inset-y-0 start-3 my-auto h-4 w-4 text-ink-muted" aria-hidden />
        <input
          type="search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="جستجوی شهر… (مثلاً لندن، Toronto)"
          aria-controls={listId}
          autoComplete="off"
          autoCapitalize="off"
          spellCheck={false}
          className="min-h-11 w-full rounded-xl border border-border bg-surface-subtle ps-9 pe-3 text-base text-ink outline-none placeholder:text-ink-muted focus:ring-2 focus:ring-accent/40"
        />
      </label>

      <ul id={listId} role="listbox" aria-label="منطقه‌های زمانی" className="max-h-64 divide-y divide-border overflow-y-auto rounded-xl border border-border bg-surface">
        {!query.trim() && <li className="bg-surface-subtle px-3 py-1.5 text-[11px] font-semibold text-ink-muted" role="presentation">پرکاربرد</li>}
        {results.map((zone) => {
          const selected = zone === value;
          return (
            <li key={zone} role="option" aria-selected={selected}>
              <button type="button" onClick={() => onChange(zone)}
                className={cn("flex min-h-12 w-full items-center gap-3 px-3 py-2 text-start", selected ? "bg-accent/10" : "hover:bg-surface-subtle")}>
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm font-medium text-ink">{zoneLabel(zone)}</span>
                  <span className="block truncate text-[11px] text-ink-muted" dir="ltr">{zone}</span>
                </span>
                <span className="shrink-0 text-end">
                  <span className="block text-sm tabular-nums text-ink">{zoneClock(zone, now)}</span>
                  <span className="block text-[10px] text-ink-muted">{zoneOffsetLabel(zone, now)}</span>
                </span>
                {selected && <Check className="h-4 w-4 shrink-0 text-accent" aria-hidden />}
              </button>
            </li>
          );
        })}
        {results.length === 0 && <li className="px-3 py-4 text-center text-xs text-ink-muted">پیدا نشد؛ نام شهر را به انگلیسی هم امتحان کنید.</li>}
      </ul>
    </div>
  );
}
