import { cleanup, render, screen, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DecisionEvidence } from "./DecisionEvidence";
import { CreamConfirm } from "./CreamConfirm";
import type { DecisionEvidence as Evidence } from "../types";

const decision: Evidence = {
  run_id: "run", attempt_count: 2, mode: "hold", shadow: false,
  options: { first: "گزینه اول" },
  judgments: { relevance: { type: "score", score: 0.8, confidence: 0.7, probabilities: { first: 0.6 } } },
  blocker: "low_confidence", clarification_question: "کدام گزینه را می‌خواهید؟",
};
afterEach(cleanup);

describe("DecisionEvidence", () => {
  it("renders nothing when evidence is absent", () => {
    const { container } = render(<DecisionEvidence />);
    expect(container).toBeEmptyDOMElement();
  });
  it("accepts null and labels a successful evaluation as a result", () => {
    const { container, rerender } = render(<DecisionEvidence decision={null} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<DecisionEvidence decision={{ ...decision, mode: "show_draft", blocker: "supported_requires_confirm" }} />);
    expect(screen.getByText(/نتیجهٔ بررسی: پیشنهاد به تأیید شما نیاز دارد/)).toBeInTheDocument();
    expect(screen.queryByText(/مانع:/)).not.toBeInTheDocument();
  });
  it("shows evidence and asks for explicit review on hold", () => {
    const onAcknowledge = vi.fn();
    render(<DecisionEvidence decision={decision} acknowledged={false} onAcknowledge={onAcknowledge} />);
    expect(screen.getByText(/۲ از ۳/)).toBeInTheDocument();
    expect(screen.getByText(/۷۰٪/)).toBeInTheDocument();
    expect(screen.getByText("کدام گزینه را می‌خواهید؟")).toBeInTheDocument();
    expect(screen.getAllByText(/گزینه اول/).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("checkbox"));
    expect(onAcknowledge).toHaveBeenCalledWith(true);
  });
  it("requires review before confirming a held draft", () => {
    const confirm = vi.fn();
    render(<CreamConfirm title="پیشنهاد" fields={[]} decision={decision} onConfirm={confirm} onCancel={() => {}} />);
    const button = screen.getByRole("button", { name: "تأیید و ثبت" });
    expect(button).toBeDisabled();
    fireEvent.click(screen.getByRole("checkbox"));
    expect(button).toBeEnabled();
    fireEvent.click(button);
    expect(confirm).toHaveBeenCalledWith(true);
  });
  it("identifies a shadow code block and distinguishes selected and latest attempts", () => {
    render(<DecisionEvidence decision={{ ...decision, shadow: true, code_blocked: true, selected_attempt: 1, latest_attempt: 2, attempts: [
      { attempt: 1, llm_model: "model-a", jev_model: "jev", elapsed_ms: 40, mode: "rewrite", blocker: "low_confidence", judgments: { supported: { type: "noul", noul: 0.8 } }, questions: {} },
      { attempt: 2, llm_model: "model-b", jev_model: "", elapsed_ms: 50, mode: "hold", blocker: "domain_validation_failed", judgments: {}, questions: {} },
    ] }} />);
    expect(screen.getByText(/اعتبارسنجی برنامه مانع ثبت/)).toBeInTheDocument();
    expect(screen.getByText(/پیشنهاد از تلاش ۱/)).toBeInTheDocument();
    expect(screen.getByText(/آخرین بررسی: تلاش ۲/)).toBeInTheDocument();
    expect(screen.getAllByText(/model-a/).length).toBeGreaterThan(0);
  });
  it("does not display invalid values as probabilities", () => {
    render(<DecisionEvidence decision={{ ...decision, judgments: { supported: { type: "noul", noul: 4, confidence: -1 } } }} />);
    expect(screen.queryByText(/۴۰۰٪/)).not.toBeInTheDocument();
    expect(screen.getByText(/مقدار نامعتبر/)).toBeInTheDocument();
  });
  it("offers no confirmation for an unrepairable blocked proposal", () => {
    const reject = vi.fn();
    render(<CreamConfirm title="اتصال" fields={[]} decision={{ ...decision, code_blocked: true }} unrepairable onConfirm={vi.fn()} onCancel={() => {}} onReject={reject} />);
    expect(screen.queryByRole("button", { name: "تأیید و ثبت" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "رد" }));
    expect(reject).toHaveBeenCalled();
  });
});
