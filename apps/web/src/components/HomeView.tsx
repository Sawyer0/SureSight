"use client";

import { useEffect, useState } from "react";
import { api, type HomeStatus } from "@/lib/api";
import { strings } from "@/strings";

export function HomeView() {
  const [status, setStatus] = useState<HomeStatus | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    void api.homeStatus().then((value) => { if (active) setStatus(value); }).catch(() => { if (active) setFailed(true); });
    return () => { active = false; };
  }, []);
  if (failed) return <p className="mt-8 rounded-xl bg-white p-5 text-warning" role="status">{strings.loadError}</p>;
  if (status === null) return <p className="mt-8 text-slate-600" role="status" aria-live="polite">{strings.loading}</p>;
  const checkinLabel = status.checkin.status === "okay" ? strings.statusOkay : status.checkin.status === "none" ? strings.noCheckin : strings.statusDue;
  const ringLabel = status.ring.status === "active" ? strings.ringActive
    : status.ring.status === "pending" ? strings.ringPending
      : status.ring.status === "broken" ? strings.ringBroken : strings.ringUnlinked;
  return <section aria-label={strings.checkinPrompt} className="mt-8 grid gap-4 sm:grid-cols-2">
    <article className="card p-6"><h2 className="text-xl font-bold">{strings.checkinPrompt}</h2>
      <p aria-live="polite" className={`mt-4 rounded-lg px-4 py-3 font-semibold ${status.checkin.status === "okay" ? "bg-accentSoft text-accent" : "bg-amber-50 text-warning"}`} role="status">{checkinLabel}</p>
      {status.checkin.scheduledFor !== null && <p className="mt-3 text-sm text-slate-600">{new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short", timeZone: status.timezone }).format(new Date(status.checkin.scheduledFor))}</p>}
      <p className="mt-3 text-xs text-slate-500">{strings.timezone}: {status.timezone}</p>
    </article>
    <article className="card p-6"><h2 className="text-xl font-bold">{strings.linkStatus}</h2>
      <p className="mt-4 rounded-lg bg-accentSoft px-4 py-3 font-semibold" role="status">{ringLabel}</p>
      {status.emergency.active && <p aria-live="assertive" className="mt-4 rounded-lg bg-red-50 px-4 py-3 font-semibold text-danger" role="status">{strings.emergency}</p>}
      <a className="button button-primary mt-5" href="/link">{strings.connectRing}</a>
    </article>
  </section>;
}
