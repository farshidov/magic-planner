/** Placeholder rows while Today loads, so the screen is never blank. */
export function TodaySkeleton() {
  return (
    <div role="status" aria-label="در حال بارگذاری" className="flex flex-1 flex-col gap-3 px-4 py-4">
      <div className="h-5 w-32 rounded-lg bg-surface-subtle motion-safe:animate-pulse" />
      {[0, 1, 2, 3, 4].map((row) => (
        <div key={row} className="flex items-center gap-3 rounded-2xl border border-border bg-surface p-3">
          <div className="h-6 w-6 shrink-0 rounded-full bg-surface-subtle motion-safe:animate-pulse" />
          <div className="flex flex-1 flex-col gap-2">
            <div className="h-3.5 rounded bg-surface-subtle motion-safe:animate-pulse" style={{ width: `${82 - row * 9}%` }} />
            <div className="h-3 w-1/3 rounded bg-surface-subtle motion-safe:animate-pulse" />
          </div>
        </div>
      ))}
    </div>
  );
}

/** Shell-shaped placeholder shown while the session is restored. */
export function BootSkeleton() {
  return (
    <div dir="rtl" className="h-dvh w-full overflow-hidden bg-canvas">
      <div className="mx-auto flex h-full w-full max-w-[480px] flex-col sm:border-x sm:border-border">
        <div className="flex min-h-14 shrink-0 items-center gap-2 border-b border-border bg-surface px-4 pt-[env(safe-area-inset-top)]">
          <div className="h-11 w-11 rounded-xl bg-accent-soft" />
          <div className="h-4 w-28 rounded bg-surface-subtle" />
        </div>
        <TodaySkeleton />
      </div>
    </div>
  );
}
