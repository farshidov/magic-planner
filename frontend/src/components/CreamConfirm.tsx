import { Check, X, Sparkles } from "lucide-react";
import type { ReactNode } from "react";
import type { DecisionEvidence as Evidence } from "../types";
import { useState } from "react";
import { DecisionEvidence, requiresDecisionReview } from "./DecisionEvidence";

interface Props {
  title: string;
  subtitle?: string;
  fields: { label: string; value: string }[];
  reasoning?: string;
  extras?: ReactNode;
  onConfirm: (resolveDecision?: boolean) => void;
  decision?: Evidence | null;
  unrepairable?: boolean;
  onCancel: () => void;
  onReject?: () => void;
  confirmLabel?: string;
  rejectLabel?: string;
}

/** Cream confirm: AI proposes, user confirms and writes. */
export function CreamConfirm({
  title,
  subtitle,
  fields,
  reasoning,
  extras,
  decision,
  unrepairable = false,
  onConfirm,
  onCancel,
  onReject,
  confirmLabel = "تأیید و ثبت",
  rejectLabel = "رد",
}: Props) {
  const [acknowledged, setAcknowledged] = useState(false);
  const [edited, setEdited] = useState(false);
  return (
    <div
      dir="rtl"
      className="fixed inset-0 bg-black/40 backdrop-blur-[2px] z-50 flex items-end sm:items-center justify-center p-4 pt-[max(1rem,env(safe-area-inset-top))]"
      onClick={(e) => {
        if (e.target === e.currentTarget) onCancel();
      }}
    >
      <div className="bg-surface text-ink border border-border rounded-2xl w-full max-w-lg overflow-hidden shadow-2xl safe-pb">
        <div className="px-5 py-4 border-b border-border flex justify-between items-center bg-surface">
          <div className="flex items-center gap-2 text-ink">
            <div className="w-7 h-7 rounded-lg bg-accent-soft text-accent flex items-center justify-center">
              <Sparkles className="w-4 h-4" />
            </div>
            <h3 className="font-bold text-base">{title}</h3>
          </div>
          <button
            type="button"
            onClick={onCancel}
            aria-label="بستن"
            className="min-h-[40px] min-w-[40px] flex items-center justify-center rounded-xl text-ink-muted hover:bg-surface-subtle hover:text-ink transition-colors"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        <div className="p-5 space-y-3.5 max-h-[70vh] overflow-y-auto">
          {subtitle && <p className="text-sm text-ink-secondary leading-relaxed">{subtitle}</p>}
          {reasoning && (
            <div className="text-xs leading-relaxed bg-surface-subtle border border-border text-ink-secondary rounded-xl p-3">
              {reasoning}
            </div>
          )}
          <dl className="space-y-2">
            {fields
              .filter((f) => f.value && f.value !== "—")
              .map((f) => (
                <div key={f.label} className="flex justify-between gap-3 text-sm border-b border-border/60 pb-2">
                  <dt className="text-ink-muted font-medium">{f.label}</dt>
                  <dd className="font-semibold text-ink text-left break-words">{f.value}</dd>
                </div>
              ))}
          </dl>
          <DecisionEvidence decision={decision} acknowledged={acknowledged} onAcknowledge={unrepairable ? undefined : setAcknowledged} />
          {unrepairable && <p className="text-sm text-warning">پیشنهاد قابل ثبت آماده نشد. آن را رد کنید و دوباره تلاش کنید.</p>}
          <div onInputCapture={(event) => { if (event.target instanceof HTMLTextAreaElement || (event.target instanceof HTMLInputElement && event.target.type !== "checkbox")) setEdited(true); }}>{extras}</div>
        </div>

        <div className="p-4 flex gap-2.5 bg-surface-subtle border-t border-border">
          <button
            type="button"
            onClick={onCancel}
            className="flex-1 min-h-[44px] rounded-xl border border-border bg-surface hover:bg-surface-hover text-sm font-semibold text-ink-secondary transition-colors"
          >
            انصراف
          </button>
          {onReject && (
            <button
              type="button"
              onClick={onReject}
              className="flex-1 min-h-[44px] rounded-xl border border-border bg-surface hover:bg-surface-hover text-sm font-semibold text-danger transition-colors"
            >
              {rejectLabel}
            </button>
          )}
          {!unrepairable && <button
            type="button"
            onClick={() => onConfirm(requiresDecisionReview(decision) && (acknowledged || edited))}
            disabled={requiresDecisionReview(decision) && !acknowledged && !edited}
            className="flex-1 min-h-[44px] rounded-xl bg-accent text-accent-ink hover:bg-accent-hover text-sm font-semibold flex items-center justify-center gap-1.5 transition-colors disabled:opacity-50"
          >
            <Check className="w-4 h-4 stroke-[2.5]" />
            <span>{confirmLabel}</span>
          </button>}
        </div>
      </div>
    </div>
  );
}
