import type { DecisionEvidence as Evidence, DecisionJudgment } from "../types";

export function requiresDecisionReview(decision?: Evidence | null) {
  return Boolean(decision && (!decision.shadow || decision.code_blocked) && (decision.mode === "hold" || decision.mode === "ask_user"));
}

const blockers: Record<string, string> = {
  low_confidence: "اطمینان ارزیابی پایین است",
  ambiguity: "درخواست به توضیح بیشتری نیاز دارد",
  ambiguous: "درخواست به توضیح بیشتری نیاز دارد",
  missing_information: "اطلاعات کافی نیست",
  confidence_below_threshold: "اطمینان ارزیابی به حد لازم نرسیده است",
  no_supported_option: "گزینهٔ مناسبی با اطمینان پیدا نشد",
  condition_not_supported: "شرط موردنیاز تأیید نشده است",
  score_not_supported: "امتیاز ارزیابی به حد لازم نرسیده است",
  invalid_judgment: "نتیجهٔ ارزیابی معتبر نیست",
  supported: "ارزیابی پشتیبانی شد",
  supported_requires_confirm: "پیشنهاد به تأیید شما نیاز دارد",
  provider_error: "ارزیابی در دسترس نبود",
  decision_usage_limit: "سقف مصرف ارزیابی پر شده است",
  domain_validation_failed: "پیشنهاد شرایط لازم را نداشت",
  candidate_choice_conflict: "گزینهٔ انتخاب‌شده با پیشنهاد سازگار نیست",
  jev_shadow_disabled: "ارزیابی آزمایشی فعال نبود",
};
const percent = (value: number) => typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 1 ? `${new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 1 }).format(value * 100)}٪` : "مقدار نامعتبر";
const label = (value: string) => value.replaceAll("_", " ");
const optionLabel = (value: string | object): string => typeof value === "string" ? value : value && typeof value === "object" ? Object.values(value).filter((part) => typeof part === "string" || typeof part === "number").join("، ") : "نامشخص";
const questions: Record<string, string> = { supported: "سازگاری پیشنهاد با درخواست", actionability: "قابل اجرا بودن پیشنهاد", best_existing_initiative: "انتخاب ابتکار عمل", supports_key_result: "پشتیبانی از نتیجهٔ کلیدی", relevance: "ارتباط پیشنهاد" };
const modes: Record<string, string> = { show_draft: "آمادهٔ بررسی", auto_prefill: "پیشنهاد آماده", hold: "نیازمند بررسی", ask_user: "نیازمند پاسخ", rewrite: "نیازمند بازنویسی" };
const faNumber = (value: number) => new Intl.NumberFormat("fa-IR").format(value);
function Judgments({ judgments, options }: { judgments: Record<string, DecisionJudgment>; options: Evidence["options"] }) {
  return <>{Object.entries(judgments).map(([key, judgment]) => <div key={key}>
    <p>{questions[key] || label(key)}: {judgment.choice ? `گزینهٔ انتخاب‌شده: ${optionLabel(options[judgment.choice] ?? judgment.choice)}` : judgment.score != null ? `امتیاز: ${Number.isFinite(judgment.score) ? faNumber(judgment.score) : "مقدار نامعتبر"}` : judgment.noul != null ? `احتمال: ${percent(judgment.noul)}` : "ثبت نشده"}{judgment.confidence != null && ` · اطمینان ${percent(judgment.confidence)}`}</p>
    {Object.entries(judgment.probabilities ?? {}).map(([option, value]) => <p key={option}>احتمال {optionLabel(options[option] ?? option)}: {percent(value)}</p>)}
  </div>)}</>;
}

export function DecisionEvidence({ decision, acknowledged = false, onAcknowledge }: {
  decision?: Evidence | null;
  acknowledged?: boolean;
  onAcknowledge?: (value: boolean) => void;
}) {
  if (!decision) return null;
  return <section className="space-y-2 rounded-xl border border-border bg-surface-subtle p-3 text-xs leading-6 text-ink" aria-label="جزئیات بررسی پیشنهاد">
    <p className="font-bold">{decision.shadow ? decision.code_blocked ? "ارزیابی آزمایشی است؛ اعتبارسنجی برنامه مانع ثبت شده است" : "ارزیابی آزمایشی (در تصمیم ثبت دخالت ندارد)" : "بررسی پیشنهاد"} · تلاش {faNumber(decision.attempt_count)} از ۳</p>
    {decision.selected_attempt != null && <p>پیشنهاد از تلاش {faNumber(decision.selected_attempt)} است.</p>}
    {decision.latest_attempt != null && <p>آخرین بررسی: تلاش {faNumber(decision.latest_attempt)}</p>}
    {Object.entries(decision.options).map(([key, value]) => <p key={key}>{optionLabel(value) || label(key)}</p>)}
    <Judgments judgments={decision.judgments} options={decision.options} />
    {decision.blocker && <p>{["supported", "supported_requires_confirm", "jev_shadow_disabled"].includes(decision.blocker) ? "نتیجهٔ بررسی" : "مانع"}: {blockers[decision.blocker] || label(decision.blocker)}</p>}
    {decision.clarification_question && <p>{decision.clarification_question}</p>}
    {decision.attempts && decision.attempts.length > 0 && <details><summary className="cursor-pointer">بررسی هر تلاش</summary><ol className="space-y-2">{decision.attempts.map((attempt) => <li key={attempt.attempt} className="border-t border-border pt-2">
      <p>تلاش {faNumber(attempt.attempt)} · {modes[attempt.mode] || label(attempt.mode)} · {faNumber(attempt.elapsed_ms)} میلی‌ثانیه</p>
      <p dir="ltr" className="break-all text-left">{attempt.llm_model || "—"}{attempt.jev_model ? ` · ${attempt.jev_model}` : ""}</p>
      {attempt.blocker && <p>نتیجه: {blockers[attempt.blocker] || label(attempt.blocker)}</p>}
      {Object.keys(attempt.questions).filter((key) => !(key in attempt.judgments)).map((key) => <p key={key}>{questions[key] || label(key)}: نتیجه‌ای ثبت نشده</p>)}
      <Judgments judgments={attempt.judgments} options={decision.options} />
    </li>)}</ol></details>}
    <details><summary className="cursor-pointer">دادهٔ کامل بررسی</summary><pre dir="ltr" className="overflow-auto whitespace-pre-wrap text-left">{JSON.stringify(decision, null, 2)}</pre></details>
    {requiresDecisionReview(decision) && onAcknowledge && <label className="flex min-h-11 cursor-pointer items-center gap-2"><input type="checkbox" checked={acknowledged} onChange={(event) => onAcknowledge(event.target.checked)} />بررسی کردم؛ پاسخ/اصلاح من همین است</label>}
  </section>;
}
