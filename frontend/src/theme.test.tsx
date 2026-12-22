import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ThemeToggle } from "./components/ThemeToggle";
import { initializeTheme } from "./theme";

beforeEach(() => {
  localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
  document.head.innerHTML = '<meta name="theme-color" content="">';
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it("starts in light mode without an explicit user choice", () => {
  initializeTheme();
  render(<ThemeToggle />);
  expect(document.documentElement.dataset.theme).toBe("light");
  expect(screen.getByRole("button", { name: "تغییر به حالت تیره" }).getAttribute("aria-pressed")).toBe("false");
  expect(localStorage.getItem("wg_theme")).toBeNull();
});

it("switches the page and browser chrome, persists the choice and restores it on reload", () => {
  initializeTheme();
  const view = render(<ThemeToggle />);
  fireEvent.click(screen.getByRole("button", { name: "تغییر به حالت تیره" }));
  expect(document.documentElement.dataset.theme).toBe("dark");
  expect(document.documentElement.style.colorScheme).toBe("dark");
  expect(document.querySelector('meta[name="theme-color"]')?.getAttribute("content")).toBe("#111613");
  expect(localStorage.getItem("wg_theme")).toBe("dark");
  view.unmount();
  document.documentElement.removeAttribute("data-theme");
  initializeTheme();
  render(<ThemeToggle />);
  expect(screen.getByRole("button", { name: "تغییر به حالت روشن" }).getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(screen.getByRole("button", { name: "تغییر به حالت روشن" }));
  expect(document.documentElement.dataset.theme).toBe("light");
  expect(localStorage.getItem("wg_theme")).toBe("light");
});

it("still switches when browser storage is unavailable", () => {
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("blocked"); });
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("blocked"); });
  initializeTheme();
  render(<ThemeToggle />);
  fireEvent.click(screen.getByRole("button", { name: "تغییر به حالت تیره" }));
  expect(document.documentElement.dataset.theme).toBe("dark");
  expect(screen.getByRole("button", { name: "تغییر به حالت روشن" })).toBeTruthy();
});
