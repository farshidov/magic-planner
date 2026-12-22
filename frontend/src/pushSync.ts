import { api, type PushSubscriptionStatus } from "./api";
import { notificationStatus, pushOptedOut, pushSupported, pushSyncAction, subscribeForWebPush } from "./permissions";

/**
 * Bring this device's push subscription in line with the server on start, resume and
 * `pushsubscriptionchange`. Returns the new server status when it changed, else null.
 *
 * With permission granted (and no opt-out on this device) it subscribes again when the
 * browser has lost its subscription; it revokes only when the permission was denied.
 * A failed re-subscribe leaves the server record as it was.
 */
export async function syncPushSubscription(
  status: PushSubscriptionStatus,
  deviceId: string,
): Promise<PushSubscriptionStatus | null> {
  const action = pushSyncAction({
    available: status.available,
    hasPublicKey: Boolean(status.public_key),
    serverSubscribed: status.subscribed,
    permission: notificationStatus(),
    supported: pushSupported(),
    optedOut: pushOptedOut(deviceId),
  });
  if (action === "revoke") {
    await api.revokePushSubscription(deviceId);
    return { ...status, subscribed: false, daily_enabled: false };
  }
  if (action === "subscribe" && status.public_key) {
    await api.registerPushSubscription(await subscribeForWebPush(status.public_key, deviceId));
    return api.pushSubscriptionStatus(deviceId);
  }
  return null;
}
