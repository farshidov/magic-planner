import React, { useEffect, useId } from 'react';
import { ArrowRight, X } from 'lucide-react';

interface SheetProps {
  open: boolean;
  onClose: () => void;
  onBack?: () => void;
  title: string;
  subtitle?: string;
  children: React.ReactNode;
  footer?: React.ReactNode;
  zIndexClass?: string;
  testId?: string;
}

export function Sheet({
  open,
  onClose,
  onBack,
  title,
  subtitle,
  children,
  footer,
  zIndexClass = 'z-50',
  testId,
}: SheetProps) {
  const titleId = useId();

  useEffect(() => {
    if (!open) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        onClose();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div
      className={`fixed inset-0 ${zIndexClass} flex items-end sm:items-center justify-center bg-black/40 backdrop-blur-[2px] pt-[max(0.5rem,env(safe-area-inset-top))]`}
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      data-testid={testId}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="w-full sm:max-w-lg max-h-[92dvh] flex flex-col bg-surface text-ink rounded-t-3xl sm:rounded-2xl border border-border shadow-xl overflow-hidden safe-pb">
        {/* Header: optional Back on start, Title in center/start, Close always on end */}
        <div className="shrink-0 flex items-center justify-between gap-3 px-4 py-3 border-b border-border bg-surface">
          <div className="flex items-center gap-2 min-w-0">
            {onBack && (
              <button
                type="button"
                onClick={onBack}
                aria-label="بازگشت"
                className="min-h-[44px] min-w-[44px] -mr-2 flex items-center justify-center rounded-xl text-ink-secondary hover:bg-surface-subtle hover:text-ink transition-colors"
              >
                <ArrowRight className="w-5 h-5" />
              </button>
            )}
            <div className="min-w-0">
              <h2 id={titleId} className="text-base font-bold text-ink truncate">
                {title}
              </h2>
              {subtitle && (
                <p className="text-xs text-ink-muted truncate mt-0.5">{subtitle}</p>
              )}
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="بستن"
            className="min-h-[44px] min-w-[44px] -ml-2 flex items-center justify-center rounded-xl text-ink-secondary hover:bg-surface-subtle hover:text-ink transition-colors shrink-0"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        {/* Independent scrollable body */}
        <div className="flex-1 overflow-y-auto overscroll-contain px-4 py-4 space-y-4">
          {children}
        </div>

        {/* Pinned footer */}
        {footer && (
          <div className="shrink-0 px-4 py-3 border-t border-border bg-surface">
            {footer}
          </div>
        )}
      </div>
    </div>
  );
}
