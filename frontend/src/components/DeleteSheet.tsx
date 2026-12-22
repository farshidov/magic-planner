import { useEffect, useId, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { LoaderCircle, Trash2, X } from "lucide-react";
import { api, type DeleteMode } from "../api";
import { OKR_LABEL, type OkrLevel } from "../types";
import { cn } from "../lib/utils";

const fa = new Intl.NumberFormat("fa-IR");

/**
 * Shows everything that goes with an item before it moves to the trash.
 * Items with children can also be deleted alone; the children stay as «بدون والد».
 */
export function DeleteSheet({
  itemId,
  title,
  offline,
  onCancel,
  onConfirm,
}: {
  itemId: string;
  title: string;
  offline: boolean;
  onCancel: () => void;
  onConfirm: (mode: DeleteMode) => Promise<void>;
}) {
  const titleId = useId();
  const cancelRef = useRef<HTMLButtonElement>(null);
  const [busy, setBusy] = useState<DeleteMode | null>(null);
  const [error, setError] = useState("");
  const preview = useQuery({ queryKey: ["delete-preview", itemId], queryFn: () => api.deletePreview(itemId), enabled: !offline, retry: false });

  useEffect(() => { cancelRef.current?.focus(); }, []);

  const run = async (mode: DeleteMode) => {
    setBusy(mode);
    setError("");
    try {
      await onConfirm(mode);
    } catch (reason) {
      setError(reason instanceof Error && reason.message ? reason.message : "حذف انجام نشد. دوباره امتحان کنید.");
      setBusy(null);
    }
  };

  const rows = preview.data?.items ?? [];
  const children = preview.data?.children_total ?? 0;
  const keepDays = preview.data?.keep_days ?? 30;

  return (
    <div
      role="alertdialog"
      aria-modal="true"
      aria-labelledby={titleId}
      className="fixed inset-0 z-[60] flex items-end justify-center bg-black/40 pt-[env(safe-area-inset-top)] sm:items-center"
      onClick={onCancel}
      onKeyDown={(event) => { if (event.key === "Escape") { event.preventDefault(); onCancel(); } }}
    >
      <div dir="rtl" className="safe-pb max-h-[85vh] w-full space-y-4 overflow-y-auto rounded-t-3xl border border-border bg-surface p-5 text-ink shadow-xl sm:max-w-lg sm:rounded-2xl" onClick={(event) => event.stopPropagation()}>
        <div className="flex items-start justify-between gap-3">
          <h3 id={titleId} className="text-base font-bold leading-7">«{title}» حذف شود؟</h3>
          <button ref={cancelRef} type="button" onClick={onCancel} aria-label="انصراف" className="-mt-2 -ml-2 flex h-11 w-11 shrink-0 items-center justify-center rounded-xl text-ink-secondary hover:bg-surface-subtle"><X className="h-5 w-5" /></button>
        </div>

        {offline ? (
          <p className="text-sm text-ink-secondary">برای حذف باید آنلاین باشید.</p>
        ) : preview.isLoading ? (
          <p className="flex items-center gap-2 text-sm text-ink-muted"><LoaderCircle className="h-4 w-4 animate-spin" />در حال دیدن زیرمجموعه‌ها…</p>
        ) : preview.isError ? (
          <p className="text-sm text-danger" role="alert">فهرست زیرمجموعه‌ها نیامد. دوباره امتحان کنید.</p>
        ) : children > 0 ? (
          <div className="space-y-2">
            <p className="text-sm text-ink-secondary">این‌ها هم با آن به سطل زباله می‌روند:</p>
            <ul className="max-h-64 space-y-1 overflow-y-auto rounded-xl border border-border bg-surface-subtle/50 p-3 text-sm" data-testid="delete-preview">
              {rows.slice(1).map((row) => (
                <li key={row.id} style={{ paddingInlineStart: `${(row.depth - 1) * 14}px` }} className="flex items-baseline gap-2">
                  <span className="shrink-0 text-[11px] text-ink-muted">{row.okr_level ? OKR_LABEL[row.okr_level as OkrLevel] : ""}</span>
                  <span className={cn("min-w-0 break-words", (row.status === "done" || row.status === "dropped") && "text-ink-muted line-through")}>{row.title}</span>
                </li>
              ))}
            </ul>
            {preview.data?.truncated && <p className="text-xs text-ink-muted">فقط بخشی از فهرست نشان داده شد.</p>}
          </div>
        ) : null}

        <p className="text-xs text-ink-muted">تا {fa.format(keepDays)} روز از سطل زباله در «تنظیمات › حساب» برمی‌گردد.</p>
        {error && <p className="text-sm text-danger" role="alert">{error}</p>}

        <div className="flex flex-col gap-2">
          <button
            type="button"
            disabled={offline || preview.isLoading || busy !== null}
            onClick={() => void run("subtree")}
            className="flex min-h-12 items-center justify-center gap-2 rounded-xl bg-danger px-4 text-sm font-bold text-white disabled:opacity-50"
          >
            {busy === "subtree" ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <Trash2 className="h-4 w-4" />}
            {children > 0 ? `حذف ${fa.format(children + 1)} مورد` : "حذف"}
          </button>
          {children > 0 && (
            <button
              type="button"
              disabled={offline || busy !== null}
              onClick={() => void run("keep_children")}
              className="min-h-12 rounded-xl border border-border px-4 text-sm font-semibold text-ink hover:bg-surface-subtle disabled:opacity-50"
            >
              فقط خودش؛ زیرمجموعه‌ها بمانند
            </button>
          )}
          <button type="button" onClick={onCancel} className="min-h-11 rounded-xl px-4 text-sm text-ink-secondary hover:bg-surface-subtle">انصراف</button>
        </div>
      </div>
    </div>
  );
}
