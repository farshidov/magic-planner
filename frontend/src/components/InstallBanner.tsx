import { Download, X } from "lucide-react";
import { useEffect, useState } from "react";

interface BeforeInstallPromptEvent extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: string }>;
}

export function InstallBanner() {
  const [deferred, setDeferred] = useState<BeforeInstallPromptEvent | null>(null);
  const [hidden, setHidden] = useState(localStorage.getItem("wg_hide_install") === "1");
  const [ios, setIos] = useState(false);

  useEffect(() => {
    const ua = navigator.userAgent;
    const isIos = /iPad|iPhone|iPod/.test(ua);
    const standalone = window.matchMedia("(display-mode: standalone)").matches || (navigator as Navigator & { standalone?: boolean }).standalone;
    setIos(isIos && !standalone);
    const onPrompt = (e: Event) => {
      e.preventDefault();
      setDeferred(e as BeforeInstallPromptEvent);
    };
    window.addEventListener("beforeinstallprompt", onPrompt);
    return () => window.removeEventListener("beforeinstallprompt", onPrompt);
  }, []);

  if (hidden || (!deferred && !ios)) return null;

  return (
    <div className="bg-surface-subtle border-b border-border-strong px-3 py-2 flex items-center gap-2 text-xs">
      <Download className="w-4 h-4 shrink-0" />
      <p className="flex-1 leading-snug">
        {ios
          ? "در سافاری: اشتراک‌گذاری ← افزودن به صفحهٔ اصلی."
          : "برای دسترسی سریع، به صفحهٔ اصلی اضافه کنید."}
      </p>
      {deferred && (
        <button
          className="font-bold text-ink"
          onClick={async () => {
            await deferred.prompt();
            setDeferred(null);
          }}
        >
          نصب
        </button>
      )}
      <button
        onClick={() => {
          localStorage.setItem("wg_hide_install", "1");
          setHidden(true);
        }}
      >
        <X className="w-4 h-4 text-ink-muted" />
      </button>
    </div>
  );
}
