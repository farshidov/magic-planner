import { useEffect, useRef, type ReactNode } from "react";

/** One return control, with keyboard containment and return focus. */
export function ContextSheet({ title, onBack, children, covered = false }: { title: string; onBack: () => void; children: ReactNode; covered?: boolean }) {
  const layer = useRef<HTMLDivElement>(null);
  const back = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const origin = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    back.current?.focus();
    return () => { if (origin?.isConnected) origin.focus(); };
  }, []);
  return <div ref={layer} role="dialog" aria-modal="true" aria-label={title} aria-hidden={covered || undefined} inert={covered} dir="rtl"
    className={`fixed inset-0 z-40 mx-auto flex w-full max-w-[480px] flex-col bg-canvas text-ink pt-[env(safe-area-inset-top)] ${covered ? "invisible" : ""}`}
    onKeyDown={(event) => {
      if (event.key === "Escape") { event.preventDefault(); onBack(); }
      if (event.key !== "Tab") return;
      const elements = Array.from(layer.current?.querySelectorAll<HTMLElement>('button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex="0"]') || []);
      const first = elements[0], last = elements[elements.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
    }}>
    <header className="flex min-h-14 shrink-0 items-center justify-between border-b border-border bg-surface px-4"><h2 className="font-bold">{title}</h2><button ref={back} type="button" onClick={onBack} className="min-h-11 rounded-lg px-3 text-sm text-ink">بازگشت</button></header>
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">{children}</div>
  </div>;
}
