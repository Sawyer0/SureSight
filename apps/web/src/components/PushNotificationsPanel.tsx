"use client";

import { useEffect, useState } from "react";
import { api, type AuthMe } from "@/lib/api";
import { strings } from "@/strings";

function decodeApplicationServerKey(value: string): Uint8Array<ArrayBuffer> {
  const normalized = value.replace(/-/g, "+").replace(/_/g, "/");
  const binary = window.atob(normalized + "=".repeat((4 - normalized.length % 4) % 4));
  const bytes = new Uint8Array(new ArrayBuffer(binary.length));
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
  return bytes;
}

export function PushNotificationsPanel({ member }: { member: AuthMe }) {
  const [selectedHome, setSelectedHome] = useState(member.memberships[0]?.home_id ?? "");
  const [pushSupported, setPushSupported] = useState(false);
  const [pushSubscription, setPushSubscription] = useState<PushSubscription | null>(null);
  const [pushMessage, setPushMessage] = useState<"enabled" | "disabled" | null>(null);
  const [pushUnavailable, setPushUnavailable] = useState(false);
  const [pushPermissionDenied, setPushPermissionDenied] = useState(false);
  const [pushError, setPushError] = useState(false);
  const [pushBusy, setPushBusy] = useState(false);

  useEffect(() => {
    let active = true;
    const supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
    setPushSupported(supported);
    if (supported) {
      if (Notification.permission === "denied") setPushPermissionDenied(true);
      void navigator.serviceWorker.getRegistration().then((registration) => registration?.pushManager.getSubscription()).then((subscription) => {
        if (active && subscription) setPushSubscription(subscription);
      });
    }
    return () => { active = false; };
  }, []);

  async function turnPushOn() {
    setPushBusy(true);
    setPushError(false);
    setPushUnavailable(false);
    setPushPermissionDenied(false);
    setPushMessage(null);
    try {
      if (selectedHome === "") throw new Error("A home membership is required");
      if (Notification.permission === "denied") {
        setPushPermissionDenied(true);
        return;
      }
      const publicKey = process.env.NEXT_PUBLIC_SURESIGHT_VAPID_PUBLIC_KEY;
      if (!publicKey) {
        setPushUnavailable(true);
        return;
      }
      const permission = await Notification.requestPermission();
      if (permission !== "granted") {
        setPushPermissionDenied(permission === "denied");
        return;
      }
      const registration = await navigator.serviceWorker.register("/service-worker.js");
      const subscription = await registration.pushManager.getSubscription() ?? await registration.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: decodeApplicationServerKey(publicKey),
      });
      await api.registerPushSubscription(selectedHome, subscription);
      setPushSubscription(subscription);
      setPushMessage("enabled");
    } catch {
      setPushError(true);
    } finally {
      setPushBusy(false);
    }
  }

  async function turnPushOff() {
    setPushBusy(true);
    setPushError(false);
    setPushMessage(null);
    try {
      if (selectedHome === "" || pushSubscription === null) throw new Error("A browser subscription is required");
      const result = await api.removePushSubscription(selectedHome, pushSubscription.endpoint);
      if (!result.removed) throw new Error("The browser subscription was not removed from this home");
      await pushSubscription.unsubscribe();
      setPushSubscription(null);
      setPushMessage("disabled");
    } catch {
      setPushError(true);
    } finally {
      setPushBusy(false);
    }
  }

  return <section className="card p-6" aria-labelledby="push-heading">
    <h2 id="push-heading" className="text-xl font-bold">{strings.pushTitle}</h2>
    {!pushSupported ? <p className="mt-4 text-slate-600" role="status">{strings.pushUnavailable}</p> : <>
      <label className="mt-4 grid gap-2 font-semibold" htmlFor="push-home">{strings.pushHome}
        <select className="min-h-12 rounded-lg border border-line px-3 font-normal" id="push-home" onChange={(event) => setSelectedHome(event.currentTarget.value)} value={selectedHome}>
          {member.memberships.map((membership, index) => <option key={membership.home_id} value={membership.home_id}>{strings.pushHomeOption(index + 1, membership.role)}</option>)}
        </select>
      </label>
      {pushSubscription === null
        ? <button className="button button-primary mt-5" disabled={pushBusy || selectedHome === ""} onClick={() => void turnPushOn()} type="button">{strings.pushEnable}</button>
        : <button className="button button-secondary mt-5" disabled={pushBusy || selectedHome === ""} onClick={() => void turnPushOff()} type="button">{strings.pushDisable}</button>}
      {pushUnavailable && <p className="mt-4 text-slate-600" role="status">{strings.pushConfigMissing}</p>}
      {pushPermissionDenied && <p className="mt-4 text-slate-600" role="status">{strings.pushPermissionDenied}</p>}
      {pushMessage !== null && <p className="mt-4 text-accent" role="status">{pushMessage === "enabled" ? strings.pushEnabled : strings.pushDisabled}</p>}
      {pushError && <p className="mt-4 text-warning" role="alert">{strings.pushError}</p>}
    </>}
  </section>;
}
