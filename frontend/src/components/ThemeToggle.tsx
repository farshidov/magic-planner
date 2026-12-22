import { useSyncExternalStore } from "react";
import { Moon, Sun } from "lucide-react";
import { currentTheme, setTheme, subscribeTheme } from "../theme";

export function ThemeToggle() {
  const theme = useSyncExternalStore(subscribeTheme, currentTheme, () => "light");
  const label = theme === "dark" ? "تغییر به حالت روشن" : "تغییر به حالت تیره";
  const Icon = theme === "dark" ? Sun : Moon;
  return (
    <button
      type="button"
      aria-label={label}
      aria-pressed={theme === "dark"}
      title={label}
      onClick={() => setTheme(theme === "dark" ? "light" : "dark")}
      className="min-h-11 min-w-11 shrink-0 rounded-xl border border-border bg-surface text-ink-secondary hover:bg-surface-hover hover:text-ink flex items-center justify-center"
    >
      <Icon aria-hidden="true" className="h-5 w-5" />
    </button>
  );
}
