export type Theme = "light" | "dark";

const STORAGE_KEY = "wg_theme";
const CHANGE_EVENT = "wg:theme-change";
const CANVAS = { light: "#F7F6F2", dark: "#111613" };

export function currentTheme(): Theme {
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

function applyTheme(theme: Theme) {
  document.documentElement.dataset.theme = theme;
  document.documentElement.style.colorScheme = theme;
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", CANVAS[theme]);
}

export function initializeTheme(): Theme {
  let theme: Theme = "light";
  try {
    if (localStorage.getItem(STORAGE_KEY) === "dark") theme = "dark";
  } catch {
    // Appearance still works when storage is unavailable.
  }
  applyTheme(theme);
  return theme;
}

export function setTheme(theme: Theme) {
  applyTheme(theme);
  try {
    localStorage.setItem(STORAGE_KEY, theme);
  } catch {
    // Keep this page usable even if the preference cannot be saved.
  }
  window.dispatchEvent(new Event(CHANGE_EVENT));
}

export function subscribeTheme(onChange: () => void) {
  const onStorage = (event: StorageEvent) => {
    if (event.key !== STORAGE_KEY && event.key !== null) return;
    initializeTheme();
    onChange();
  };
  window.addEventListener(CHANGE_EVENT, onChange);
  window.addEventListener("storage", onStorage);
  return () => {
    window.removeEventListener(CHANGE_EVENT, onChange);
    window.removeEventListener("storage", onStorage);
  };
}
