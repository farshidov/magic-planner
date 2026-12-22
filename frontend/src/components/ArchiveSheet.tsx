import { X } from "lucide-react";
import type { WorkItem } from "../types";
import { prettyIso } from "../jalali";

interface Props {
  items: WorkItem[];
  onClose: () => void;
  onOpen: (item: WorkItem) => void;
}

export function ArchiveSheet({ items, onClose, onOpen }: Props) {
  const done = items
    .filter((i) => i.status === "done")
    .slice()
    .sort((a, b) => (b.updated_at || "").localeCompare(a.updated_at || ""));
  const groups = new Map<string, WorkItem[]>();
  for (const item of done) {
    const key = item.due_on || item.updated_at.slice(0, 10);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(item);
  }
  return (
    <div className="fixed inset-0 z-40 bg-black/60 flex items-end justify-center pt-[env(safe-area-inset-top)]" onClick={onClose}>
      <div
        dir="rtl"
        className="w-full max-w-[480px] max-h-[80vh] overflow-y-auto overflow-x-hidden bg-surface rounded-t-3xl p-5"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex justify-between mb-4">
          <h3 className="font-bold text-ink">انجام‌شده‌ها</h3>
          <button onClick={onClose} aria-label="بستن" className="text-ink-muted">
            <X className="w-5 h-5" />
          </button>
        </div>
        {done.length === 0 && <p className="text-sm text-ink-muted">هنوز کاری تمام نشده.</p>}
        {[...groups.entries()].map(([day, rows]) => (
          <section key={day} className="mb-4">
            <p className="text-xs font-bold text-ink-muted mb-2">{prettyIso(day) || day}</p>
            {rows.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => onOpen(item)}
                className="w-full text-right border border-border rounded-xl p-3 mb-2"
              >
                <p className="font-bold text-sm text-ink-secondary line-through break-words">{item.title}</p>
              </button>
            ))}
          </section>
        ))}
      </div>
    </div>
  );
}
