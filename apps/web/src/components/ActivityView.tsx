"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { strings } from "@/strings";

type Activity = Awaited<ReturnType<typeof api.dashboardActivity>>;

export function ActivityView() {
  const [activity, setActivity] = useState<Activity | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let active = true;
    void api.homeStatus().then((home) => api.dashboardActivity(home.homeId)).then((result) => {
      if (active) setActivity(result);
    }).catch(() => {
      if (active) setFailed(true);
    }).finally(() => {
      if (active) setLoading(false);
    });
    return () => { active = false; };
  }, []);

  if (loading) return <p className="mt-8" role="status">{strings.loading}</p>;
  if (failed || activity === null) return <p className="mt-8 text-warning" role="alert">{strings.activityLoadError}</p>;

  return <div className="mt-8 grid gap-5 lg:grid-cols-2">
    <section className="card p-6" aria-labelledby="alert-history-title">
      <h2 id="alert-history-title" className="text-xl font-bold">{strings.alertHistoryTitle}</h2>
      {activity.alerts.length === 0
        ? <p className="mt-3 text-sm text-slate-600">{strings.alertHistoryEmpty}</p>
        : <ol className="mt-4 grid gap-3">
          {activity.alerts.map((alert) => <li key={alert.event_id} className="rounded-lg border p-3">
            <p className="font-semibold">{alert.camera_name}: {alert.message}</p>
            <p className="mt-1 text-sm text-slate-600">
              {strings.alertHistoryTransition(alert.transition)} · {formatDate(alert.delivered_at)} · {alert.channel}
            </p>
          </li>)}
        </ol>}
    </section>

    <section className="card p-6" aria-labelledby="coverage-check-history-title">
      <h2 id="coverage-check-history-title" className="text-xl font-bold">{strings.coverageCheckHistoryTitle}</h2>
      <p className="mt-2 text-sm text-slate-600">{strings.coverageCheckHistoryPrivacy}</p>
      {activity.coverage_checks.length === 0
        ? <p className="mt-3 text-sm text-slate-600">{strings.coverageCheckHistoryEmpty}</p>
        : <ol className="mt-4 grid gap-3">
          {activity.coverage_checks.map((check, index) => <li key={`${check.camera_name}-${check.checked_at}-${index}`} className="rounded-lg border p-3">
            <p className="font-semibold">{check.camera_name}: {check.outcome}</p>
            <p className="mt-1 text-sm text-slate-600">{formatDate(check.checked_at)}</p>
          </li>)}
        </ol>}
    </section>
  </div>;
}

function formatDate(value: string): string {
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" })
    .format(new Date(value));
}
