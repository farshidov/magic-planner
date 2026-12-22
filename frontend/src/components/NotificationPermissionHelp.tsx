import { useState } from "react";
import { BellRing } from "lucide-react";
import { Sheet } from "./Sheet";
import { notificationStatus } from "../permissions";

type Platform = "ios_app" | "ios_browser" | "android_app" | "android_browser" | "desktop";

export function permissionPlatform(ua = navigator.userAgent): Platform {
  const standalone = typeof window !== "undefined" && (
    window.matchMedia?.("(display-mode: standalone)").matches
    || (navigator as Navigator & { standalone?: boolean }).standalone === true
  );
  // iPadOS asks for the desktop site and reports "Macintosh" with touch.
  const ios = /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1);
  if (ios) return standalone ? "ios_app" : "ios_browser";
  if (/Android/.test(ua)) return standalone ? "android_app" : "android_browser";
  return "desktop";
}

/** Where the switch is, per device. A denied permission can't be asked again from the page. */
export const PERMISSION_STEPS: Record<Platform, string[]> = {
  ios_app: [
    "«تنظیمات» آیفون را باز کنید.",
    "«اعلان‌ها» را بزنید و Magic Planner را پیدا کنید.",
    "«اجازهٔ اعلان» را روشن کنید و به برنامه برگردید.",
  ],
  ios_browser: [
    "روی آیفون، یادآوری فقط در برنامهٔ نصب‌شده کار می‌کند.",
    "در Safari دکمهٔ اشتراک‌گذاری را بزنید و «افزودن به صفحهٔ اصلی» را انتخاب کنید.",
    "برنامه را از صفحهٔ اصلی باز کنید و یادآوری را روشن کنید.",
  ],
  android_app: [
    "«تنظیمات» گوشی را باز کنید و به «برنامه‌ها» بروید.",
    "Magic Planner (یا Chrome) را پیدا کنید و «اعلان‌ها» را بزنید.",
    "اعلان‌ها را روشن کنید و به برنامه برگردید.",
  ],
  android_browser: [
    "در Chrome روی نماد کنار نشانی سایت (قفل یا ⓘ) بزنید.",
    "«مجوزها» یا «تنظیمات سایت» را باز کنید.",
    "«اعلان‌ها» را روی «اجازه دادن» بگذارید و به این صفحه برگردید.",
  ],
  desktop: [
    "روی نماد کنار نشانی سایت (قفل یا ⓘ) بزنید.",
    "«تنظیمات سایت» را باز کنید.",
    "«اعلان‌ها» را روی «اجازه دادن» بگذارید و به این صفحه برگردید.",
  ],
};

export function NotificationPermissionHelp({
  open,
  onClose,
  onGranted,
}: {
  open: boolean;
  onClose: () => void;
  /** Permission is back: subscribe this device and close. */
  onGranted: () => void;
}) {
  const [stillOff, setStillOff] = useState(false);
  const steps = PERMISSION_STEPS[permissionPlatform()];

  const recheck = () => {
    if (notificationStatus() === "granted") {
      setStillOff(false);
      onGranted();
      return;
    }
    setStillOff(true);
  };

  return (
    <Sheet
      open={open}
      onClose={() => { setStillOff(false); onClose(); }}
      title="روشن کردن یادآوری"
      subtitle="اجازهٔ اعلان رد شده است؛ مرورگر دوباره نمی‌پرسد و باید از تنظیمات روشنش کنید."
      testId="notification-permission-help"
      footer={(
        <button
          type="button"
          onClick={recheck}
          className="w-full min-h-12 rounded-xl bg-accent text-accent-ink hover:bg-accent-hover text-sm font-bold flex items-center justify-center gap-2 transition-colors"
        >
          <BellRing className="w-4 h-4" />
          روشن کردم، بررسی کن
        </button>
      )}
    >
      <ol className="list-decimal ps-5 space-y-3 text-sm leading-7 text-ink">
        {steps.map((step) => <li key={step}>{step}</li>)}
      </ol>
      {stillOff && (
        <p role="status" className="mt-4 rounded-xl bg-danger-soft text-danger text-xs font-bold px-3 py-2">
          هنوز خاموش است. مراحل بالا را انجام دهید و دوباره بزنید.
        </p>
      )}
    </Sheet>
  );
}
