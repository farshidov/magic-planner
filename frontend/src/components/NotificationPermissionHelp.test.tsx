import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { NotificationPermissionHelp, PERMISSION_STEPS, permissionPlatform } from "./NotificationPermissionHelp";

const IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148";
const ANDROID = "Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 Chrome/131.0 Mobile Safari/537.36";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("permissionPlatform", () => {
  it("tells the installed app from the browser on iPhone and Android", () => {
    const standalone = (value: boolean) => vi.stubGlobal("matchMedia", () => ({ matches: value }));
    standalone(true);
    expect(permissionPlatform(IPHONE)).toBe("ios_app");
    expect(permissionPlatform(ANDROID)).toBe("android_app");
    standalone(false);
    expect(permissionPlatform(IPHONE)).toBe("ios_browser");
    expect(permissionPlatform(ANDROID)).toBe("android_browser");
    expect(permissionPlatform("Mozilla/5.0 (Windows NT 10.0) Chrome/131.0")).toBe("desktop");
  });
});

describe("NotificationPermissionHelp", () => {
  it("shows where to switch it on and turns reminders on once permission is back", () => {
    vi.stubGlobal("matchMedia", () => ({ matches: false }));
    vi.stubGlobal("Notification", { permission: "denied" });
    const onGranted = vi.fn();
    render(<NotificationPermissionHelp open onClose={() => undefined} onGranted={onGranted} />);
    const platform = permissionPlatform();
    PERMISSION_STEPS[platform].forEach((step) => expect(screen.getByText(step)).toBeInTheDocument());

    fireEvent.click(screen.getByRole("button", { name: /روشن کردم، بررسی کن/ }));
    expect(screen.getByRole("status")).toHaveTextContent("هنوز خاموش است");
    expect(onGranted).not.toHaveBeenCalled();

    vi.stubGlobal("Notification", { permission: "granted" });
    fireEvent.click(screen.getByRole("button", { name: /روشن کردم، بررسی کن/ }));
    expect(onGranted).toHaveBeenCalledOnce();
  });
});
