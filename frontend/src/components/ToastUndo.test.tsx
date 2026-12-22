import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ToastUndo } from "./ToastUndo";

afterEach(cleanup);

describe("ToastUndo", () => {
  it("says the next copy of a repeating task was created", () => {
    render(
      <ToastUndo
        undo={{ id: "a", label: "«فروش لپتاپ» انجام شد", item_id: "a", previous_status: "not_started", detail: "نوبت فردا ساخته شد" }}
        onUndo={vi.fn()}
        onDismiss={vi.fn()}
      />,
    );
    expect(screen.getByTestId("undo-toast")).toHaveTextContent("نوبت فردا ساخته شد");
  });

  it("shows no extra line for a one-off task", () => {
    render(
      <ToastUndo
        undo={{ id: "a", label: "«خرید» انجام شد", item_id: "a", previous_status: "not_started" }}
        onUndo={vi.fn()}
        onDismiss={vi.fn()}
      />,
    );
    expect(screen.getByTestId("undo-toast")).not.toHaveTextContent("نوبت");
  });
});
