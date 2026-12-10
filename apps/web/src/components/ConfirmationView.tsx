"use client";

import { useEffect, useState } from "react";
import { api, type Confirmation } from "@/lib/api";
import { strings } from "@/strings";

type ConfirmationViewProps = { id: string };

export function ConfirmationView({ id }: ConfirmationViewProps) {
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    void api.confirmation(id).then((value) => { if (active) setConfirmation(value); }).catch(() => { if (active) setFailed(true); });
    return () => { active = false; };
  }, [id]);
  async function respond(action: "accept" | "decline"): Promise<void> {
    setBusy(true); setMessage(null);
    try {
      await api.respondToConfirmation(id, action);
      setMessage(null);
      setConfirmation((current) => current === null ? current : { ...current, status: action === "accept" ? "approved" : "declined" });
    } catch { setMessage(strings.confirmError); } finally { setBusy(false); }
  }
  if (failed) return <p className="mt-6 text-warning" role="status" aria-live="assertive">{strings.loginRequired}</p>;
  if (confirmation === null) return <p className="mt-6 text-slate-600" role="status" aria-live="polite">{strings.loading}</p>;
  const active = confirmation.status === "pending";
  return <div className="mt-6">
    <p className="text-lg leading-7">{confirmation.summary}</p>
    <dl className="mt-5 grid gap-3 rounded-xl bg-paper p-4 text-sm sm:grid-cols-2">
      <div><dt className="font-semibold">{strings.requestedBy}</dt><dd>{confirmation.requestedBy}</dd></div>
      <div><dt className="font-semibold">{strings.expires}</dt><dd>{new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short", timeZone: confirmation.timezone }).format(new Date(confirmation.expiresAt))}</dd></div>
    </dl>
    <p className="mt-4 text-sm text-slate-600">{strings.status}: {confirmation.status}</p>
    {active ? <div className="mt-7 flex flex-col gap-3 sm:flex-row">
      <button className="button button-primary" disabled={busy} onClick={() => { void respond("accept"); }} type="button">{strings.confirmAccept}</button>
      <button className="button button-secondary" disabled={busy} onClick={() => { void respond("decline"); }} type="button">{strings.confirmDecline}</button>
    </div> : <p className="mt-5 rounded-xl bg-paper p-4" role="status">{confirmation.status === "expired" ? strings.confirmExpired : confirmation.status === "superseded" ? strings.confirmSuperseded : strings.confirmSuccess}</p>}
    {message !== null && <p className="mt-4" role="status" aria-live="polite">{message}</p>}
  </div>;
}
