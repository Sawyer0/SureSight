"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { api, type AuthMe } from "@/lib/api";
import { PushNotificationsPanel } from "@/components/PushNotificationsPanel";
import { ConditionAlertSettings } from "@/components/ConditionAlertSettings";
import { strings } from "@/strings";

export function SettingsView() {
  const [member, setMember] = useState<AuthMe | null>(null);
  const [loading, setLoading] = useState(true);
  const [deletionPhrase, setDeletionPhrase] = useState("");
  const [deletionBusy, setDeletionBusy] = useState(false);
  const [deletionMessage, setDeletionMessage] = useState("");
  const [deletionError, setDeletionError] = useState(false);
  useEffect(() => {
    let active = true;
    void api.me().then((value) => { if (active) setMember(value); }).catch(() => {
      if (active) setMember(null);
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, []);

  if (loading) return <p className="mt-8" role="status">{strings.loading}</p>;
  if (member === null) return <section className="card mt-8 p-6"><p>{strings.authRequired}</p><Link className="button button-primary mt-4" href="/login">{strings.signIn}</Link></section>;

  const holderHome = member.memberships.find((membership) => membership.role === "holder");
  async function deleteAccount(): Promise<void> {
    if (holderHome === undefined || deletionPhrase !== "DELETE MY DATA" || deletionBusy) return;
    setDeletionBusy(true);
    setDeletionError(false);
    setDeletionMessage("");
    try {
      const result = await api.deleteAccount(holderHome.home_id, deletionPhrase);
      setDeletionMessage(result.confirmation_email_sent
        ? strings.accountDeletionComplete : strings.accountDeletionEmailFailed);
      setDeletionPhrase("");
    } catch {
      setDeletionError(true);
    } finally {
      setDeletionBusy(false);
    }
  }

  return <div className="mt-8 grid gap-5 sm:grid-cols-2">
    <PushNotificationsPanel member={member} />
    {holderHome !== undefined && <ConditionAlertSettings homeId={holderHome.home_id} />}
    <section className="card p-6 sm:col-span-2" aria-labelledby="account-deletion-title">
      <h2 id="account-deletion-title" className="text-lg font-bold">{strings.accountDeletionTitle}</h2>
      <p className="mt-3 text-sm text-slate-700">{strings.accountDeletionDetails}</p>
      {holderHome === undefined
        ? <p className="mt-4 text-sm text-slate-600">{strings.accountDeletionNotAvailable}</p>
        : <form className="mt-4 grid gap-3" onSubmit={(event) => { event.preventDefault(); void deleteAccount(); }}>
          <label className="grid gap-2 text-sm font-semibold" htmlFor="account-deletion-phrase">
            {strings.accountDeletionPhraseLabel}
            <input id="account-deletion-phrase" autoComplete="off" value={deletionPhrase}
              onChange={(event) => { setDeletionPhrase(event.target.value); setDeletionError(false); }} />
          </label>
          <button className="button button-secondary justify-self-start" type="submit"
            disabled={deletionBusy || deletionPhrase !== "DELETE MY DATA"}>
            {deletionBusy ? strings.accountDeletionBusy : strings.accountDeletionButton}
          </button>
          {deletionError && <p className="text-warning" role="alert">{strings.accountDeletionError}</p>}
          {deletionMessage !== "" && <p role="status">{deletionMessage}</p>}
        </form>}
    </section>
  </div>;
}
