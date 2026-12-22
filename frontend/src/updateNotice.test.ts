import { describe, expect, it, vi } from "vitest";
import { decideUpdateNotice, parseUpdateSignal } from "./components/UpdateNotice";

describe("release update notice", () => {
  it("parses a release deep link", () => {
    expect(parseUpdateSignal("?wg_update=1&release_version=0.8.1")).toEqual({
      forced: true,
      releaseVersion: "0.8.1",
    });
  });

  it("opens a forced notice even when the normal version was already seen", () => {
    expect(decideUpdateNotice({
      remoteVersion: "0.8.1",
      runningVersion: "0.8.0",
      seenVersion: "0.8.0",
      signal: { forced: true, releaseVersion: "0.8.1" },
    })).toEqual({ open: true, stale: true, clearSignal: false });
  });

  it("clears a release deep link without reloading when this bundle is current", () => {
    expect(decideUpdateNotice({
      remoteVersion: "0.8.1",
      runningVersion: "0.8.1",
      seenVersion: "0.8.1",
      signal: { forced: true, releaseVersion: "0.8.1" },
    })).toEqual({ open: false, stale: false, clearSignal: true });
  });

  it("keeps the ordinary release-notes notice for an unseen bundle", () => {
    expect(decideUpdateNotice({
      remoteVersion: "0.8.1",
      runningVersion: "0.8.1",
      seenVersion: "0.8.0",
      signal: { forced: false, releaseVersion: null },
    })).toEqual({ open: true, stale: false, clearSignal: false });
  });
});

describe("automatic update", () => {
  it("reloads by itself once per remote version, then falls back to the sheet", async () => {
    const { shouldAutoReload } = await import("./components/UpdateNotice");
    const store = new Map<string, string>();
    const storage = { getItem: (key: string) => store.get(key) ?? null, setItem: (key: string, value: string) => { store.set(key, value); } };
    expect(shouldAutoReload("0.11.2", 1_000, storage)).toBe(true);
    expect(shouldAutoReload("0.11.2", 60_000, storage)).toBe(false); // still stale after a reload: show the sheet instead of looping
    expect(shouldAutoReload("0.11.3", 61_000, storage)).toBe(true);
    expect(shouldAutoReload("0.11.3", 61_000 + 11 * 60_000, storage)).toBe(true);
    expect(shouldAutoReload("0.11.4", 0, null)).toBe(false);
  });
});

describe("service-worker release activation", () => {
  const worker = (version: string) => Object.assign(new EventTarget(), {
    state: "installing" as ServiceWorkerState,
    postMessage: (_message: unknown, ports: MessagePort[]) => ports[0].postMessage({ version }),
  });
  const container = (controllerVersion: string, onUpdate: (sw: EventTarget & { controller: unknown }, registration: { installing: unknown }) => void) => {
    const sw = Object.assign(new EventTarget(), { controller: worker(controllerVersion) as unknown });
    const registration = {
      installing: null as unknown,
      waiting: null,
      update: vi.fn(async () => { onUpdate(sw, registration); }),
    };
    return { sw: Object.assign(sw, { getRegistration: async () => registration }) as unknown as ServiceWorkerContainer, registration };
  };

  it("is ready at once when the controlling worker already serves the release", async () => {
    const { activateRelease } = await import("./components/UpdateNotice");
    const { sw, registration } = container("0.12.0", () => undefined);
    await expect(activateRelease("0.12.0", sw)).resolves.toBe(true);
    expect(registration.update).not.toHaveBeenCalled();
  });

  it("waits for the new worker to take control, without wiping caches", async () => {
    const { activateRelease } = await import("./components/UpdateNotice");
    const { sw } = container("0.11.8", (target, registration) => {
      const incoming = worker("0.12.0");
      registration.installing = incoming;
      setTimeout(() => {
        target.controller = incoming;
        target.dispatchEvent(new Event("controllerchange"));
      }, 10);
    });
    await expect(activateRelease("0.12.0", sw)).resolves.toBe(true);
  });

  it("gives up quickly when the new worker fails to install", async () => {
    const { activateRelease } = await import("./components/UpdateNotice");
    const { sw } = container("0.11.8", (_target, registration) => {
      const incoming = worker("0.12.0");
      registration.installing = incoming;
      setTimeout(() => {
        incoming.state = "redundant";
        incoming.dispatchEvent(new Event("statechange"));
      }, 10);
    });
    const started = Date.now();
    await expect(activateRelease("0.12.0", sw, 5_000)).resolves.toBe(false);
    expect(Date.now() - started).toBeLessThan(2_000);
  });
});
