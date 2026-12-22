import { RotateCcw, X } from 'lucide-react';
import type { UndoRecord } from '../types';

interface ToastUndoProps {
  undo: UndoRecord | null;
  onUndo: (record: UndoRecord) => void;
  onDismiss: () => void;
}

export function ToastUndo({ undo, onUndo, onDismiss }: ToastUndoProps) {
  if (!undo) return null;

  return (
    <div
      role="status"
      aria-live="polite"
      data-testid="undo-toast"
      className="fixed bottom-[calc(5rem+env(safe-area-inset-bottom))] md:bottom-6 left-4 right-4 md:left-6 md:right-auto md:w-96 z-[80] flex items-center justify-between gap-3 px-4 py-3 rounded-2xl bg-ink text-surface shadow-lg border border-ink"
    >
      <div className="min-w-0 flex-1">
        <p className="text-sm font-medium line-clamp-2">{undo.label}</p>
        {undo.detail && <p className="text-xs text-surface/90 mt-0.5 leading-5">{undo.detail}</p>}
      </div>
      <div className="flex items-center gap-1 shrink-0">
        <button
          type="button"
          onClick={() => onUndo(undo)}
          className="min-h-[40px] px-3 py-1.5 rounded-xl bg-surface text-ink text-xs font-bold flex items-center gap-1.5 hover:bg-surface-subtle transition-colors whitespace-nowrap"
        >
          <RotateCcw className="w-3.5 h-3.5" />
          لغو
        </button>
        <button
          type="button"
          onClick={onDismiss}
          aria-label="بستن پیام بازگردانی"
          className="min-h-[40px] min-w-[40px] flex items-center justify-center rounded-xl text-surface/75 hover:text-surface hover:bg-surface/10 transition-colors"
        >
          <X className="w-4 h-4" />
        </button>
      </div>
    </div>
  );
}
