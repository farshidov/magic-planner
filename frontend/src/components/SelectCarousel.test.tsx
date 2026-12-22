import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SelectCarousel, type CarouselOption } from "./SelectCarousel";

const options: CarouselOption[] = [
  { key: "morning", label: "صبح زود" },
  { key: "afternoon", label: "بعدازظهر", description: "بعد از ناهار" },
  { key: "night", label: "شب" },
];

function Harness({ mode, initial = [], onChange }: { mode: "single" | "multi"; initial?: string[]; onChange?: (v: string[]) => void }) {
  const [value, setValue] = useState(initial);
  return <SelectCarousel options={options} mode={mode} value={value} label="زمان کار عمیق" onChange={(next) => { setValue(next); onChange?.(next); }} />;
}

describe("SelectCarousel", () => {
  afterEach(cleanup);

  it("selects exactly one card in single mode", () => {
    const onChange = vi.fn();
    render(<Harness mode="single" onChange={onChange} />);
    const group = screen.getByRole("radiogroup", { name: "زمان کار عمیق" });
    expect(group).toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: /بعدازظهر/ }));
    fireEvent.click(screen.getByRole("radio", { name: /شب/ }));
    expect(onChange).toHaveBeenLastCalledWith(["night"]);
    expect(screen.getByRole("radio", { name: /شب/ })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByRole("radio", { name: /بعدازظهر/ })).toHaveAttribute("aria-checked", "false");
  });

  it("toggles several cards in multi mode", () => {
    const onChange = vi.fn();
    render(<Harness mode="multi" onChange={onChange} />);
    fireEvent.click(screen.getByRole("button", { name: /صبح زود/ }));
    fireEvent.click(screen.getByRole("button", { name: /شب/ }));
    expect(onChange).toHaveBeenLastCalledWith(["morning", "night"]);
    fireEvent.click(screen.getByRole("button", { name: /صبح زود/ }));
    expect(onChange).toHaveBeenLastCalledWith(["night"]);
    expect(screen.getByRole("button", { name: /شب/ })).toHaveAttribute("aria-pressed", "true");
  });

  it("moves selection with arrow keys in single mode", () => {
    const onChange = vi.fn();
    render(<Harness mode="single" initial={["morning"]} onChange={onChange} />);
    const group = screen.getByRole("radiogroup");
    fireEvent.keyDown(group, { key: "ArrowDown" });
    expect(onChange).toHaveBeenLastCalledWith(["afternoon"]);
    expect(screen.getByRole("radio", { name: /بعدازظهر/ })).toHaveFocus();
    fireEvent.keyDown(group, { key: "End" });
    expect(screen.getByRole("radio", { name: /شب/ })).toHaveFocus();
  });

  it("marks voice-matched cards as highlighted and respects disabled", () => {
    const onChange = vi.fn();
    render(<SelectCarousel options={options} mode="single" value={[]} label="x" highlightKeys={["night"]} disabled onChange={onChange} />);
    const night = screen.getByRole("radio", { name: /شب/ });
    expect(night).toHaveAttribute("data-highlighted", "true");
    fireEvent.click(night);
    expect(onChange).not.toHaveBeenCalled();
  });
});
