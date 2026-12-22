import { useState } from 'react';
import { AlertTriangle, Check, Edit3, RefreshCw, Sparkles, X } from 'lucide-react';
import { OKR_LABEL } from '../types';

export interface ProposalOperation {
  op?: string;
  level?: string;
  title?: string;
  parent_id?: string | null;
}

export interface ProposalLike {
  id?: string;
  summary: string;
  rationale?: string | null;
  operations?: ProposalOperation[];
  status?: string;
}

interface AiConfirmationCardProps {
  proposal: ProposalLike;
  busy?: boolean;
  conflictError?: string | null;
  onConfirm: (edits?: { edited_title?: string }) => void;
  onReject: () => void;
  onRefreshProposal?: () => void;
}

export function AiConfirmationCard({
  proposal,
  busy = false,
  conflictError,
  onConfirm,
  onReject,
  onRefreshProposal,
}: AiConfirmationCardProps) {
  const operations = proposal.operations || [];
  const singleOp = operations.length === 1 ? operations[0] : null;
  const [editing, setEditing] = useState(false);
  const [draftTitle, setDraftTitle] = useState(singleOp?.title ?? '');

  const isExpired = proposal.status === 'expired';
  const isConflict = proposal.status === 'conflict' || Boolean(conflictError);

  return (
    <div
      data-testid={`ai-proposal-${proposal.id || 'card'}`}
      className={`rounded-2xl border p-4 space-y-3 shadow-xs ${
        isConflict || isExpired
          ? 'bg-warning-soft/50 border-warning/40 text-ink'
          : 'bg-accent-soft/40 border-accent/30 text-ink'
      }`}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="flex items-start gap-2.5 min-w-0">
          <div className="w-8 h-8 rounded-xl bg-accent text-accent-ink flex items-center justify-center shrink-0 mt-0.5">
            {isConflict || isExpired ? (
              <AlertTriangle className="w-4 h-4" />
            ) : (
              <Sparkles className="w-4 h-4" />
            )}
          </div>
          <div className="min-w-0">
            <p className="text-sm font-bold text-ink">{proposal.summary}</p>
            {proposal.rationale && (
              <p className="text-xs text-ink-secondary mt-0.5 leading-relaxed">
                {proposal.rationale}
              </p>
            )}
          </div>
        </div>
      </div>

      {operations.length > 0 && !editing && (
        <ul className="space-y-1.5 text-xs text-ink-secondary border-t border-border/60 pt-2.5">
          {operations.map((op, index) => (
            <li key={index} className="flex items-center gap-2">
              <span className="font-semibold text-ink">
                {op.op === 'attach'
                  ? 'اتصال'
                  : op.level
                    ? (OKR_LABEL[op.level as keyof typeof OKR_LABEL] || op.level)
                    : 'مورد'}
                :
              </span>
              <span className="truncate">{op.title ?? 'اتصال به ساختار هدف'}</span>
            </li>
          ))}
        </ul>
      )}

      {editing && singleOp && (
        <div className="space-y-1.5">
          <label
            htmlFor={`edit-proposal-${proposal.id || 'title'}`}
            className="block text-xs font-medium text-ink"
          >
            اصلاح عنوان پیش از ثبت
          </label>
          <input
            id={`edit-proposal-${proposal.id || 'title'}`}
            type="text"
            value={draftTitle}
            onChange={(e) => setDraftTitle(e.target.value)}
            className="w-full min-h-[44px] px-3 rounded-xl border border-border bg-surface text-sm text-ink focus:outline-none focus:ring-2 focus:ring-accent/40"
          />
        </div>
      )}

      {(isExpired || conflictError) && (
        <p role="alert" className="text-xs text-danger font-medium">
          {conflictError ||
            'مهلت این پیشنهاد منقضی شده است. می‌توانید پیشنهاد جدیدی دریافت کنید.'}
        </p>
      )}

      <div className="flex flex-wrap items-center gap-2 pt-1">
        {(isExpired || isConflict) && onRefreshProposal ? (
          <button
            type="button"
            disabled={busy}
            onClick={onRefreshProposal}
            className="min-h-[44px] px-4 py-2 rounded-xl bg-accent text-accent-ink text-xs font-semibold flex items-center gap-1.5 hover:bg-accent-hover disabled:opacity-50 transition-colors"
          >
            <RefreshCw className="w-4 h-4" />
            تازه‌سازی پیشنهاد
          </button>
        ) : (
          <button
            type="button"
            disabled={busy || isExpired}
            onClick={() =>
              onConfirm(editing && draftTitle.trim() ? { edited_title: draftTitle.trim() } : undefined)
            }
            className="min-h-[44px] px-4 py-2 rounded-xl bg-accent text-accent-ink text-xs font-semibold flex items-center gap-1.5 hover:bg-accent-hover disabled:opacity-50 transition-colors"
          >
            <Check className="w-4 h-4" />
            تأیید و ثبت
          </button>
        )}

        {singleOp?.title && !isExpired && !isConflict && (
          <button
            type="button"
            disabled={busy}
            onClick={() => setEditing((v) => !v)}
            className="min-h-[44px] px-3.5 py-2 rounded-xl border border-border bg-surface text-xs font-medium text-ink hover:bg-surface-subtle flex items-center gap-1.5 transition-colors"
          >
            <Edit3 className="w-3.5 h-3.5" />
            {editing ? 'بستن ویرایش' : 'اصلاح'}
          </button>
        )}

        <button
          type="button"
          disabled={busy}
          onClick={onReject}
          className="min-h-[44px] px-3.5 py-2 rounded-xl border border-border bg-surface text-xs font-medium text-ink-secondary hover:bg-surface-subtle flex items-center gap-1.5 transition-colors"
        >
          <X className="w-3.5 h-3.5" />
          رد
        </button>
      </div>
    </div>
  );
}
