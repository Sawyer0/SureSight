"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { EmptyState } from "@/components/ui/EmptyState";
import { InlineAlert } from "@/components/ui/InlineAlert";
import { Skeleton } from "@/components/ui/Skeleton";
import { formatInHomeTimezone } from "@/shared/format";
import { strings } from "@/strings";

type Activity = Awaited<ReturnType<typeof api.dashboardActivity>>;
type ActivityTab = "alerts" | "checks";

export function ActivityView() {
  const [activity, setActivity] = useState<Activity | null>(null);
  const [timeZone, setTimeZone] = useState<string | undefined>(undefined);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [mobileTab, setMobileTab] = useState<ActivityTab>("alerts");

  useEffect(() => {
    let active = true;
    void api
      .homeStatus()
      .then((home) => {
        if (active) setTimeZone(home.timezone);
        return api.dashboardActivity(home.homeId);
      })
      .then((result) => {
        if (active) setActivity(result);
      })
      .catch(() => {
        if (active) setFailed(true);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  if (loading) {
    return (
      <div aria-live="polite" className="mt-6 grid gap-8 lg:grid-cols-2" role="status">
        <span className="sr-only">{strings.loading}</span>
        <div className="grid gap-4">
          <Skeleton className="h-6 w-48" />
          <Skeleton className="h-16 w-full" />
          <Skeleton className="h-16 w-full" />
        </div>
        <div className="hidden gap-4 lg:grid">
          <Skeleton className="h-6 w-48" />
          <Skeleton className="h-16 w-full" />
          <Skeleton className="h-16 w-full" />
        </div>
      </div>
    );
  }

  if (failed || activity === null) {
    return (
      <div className="mt-6">
        <InlineAlert role="alert" tone="warn">
          {strings.activityLoadError}
        </InlineAlert>
      </div>
    );
  }

  function transitionTone(value: "opened" | "recovered" | "reminder") {
    if (value === "recovered") return "ok" as const;
    if (value === "reminder") return "accent" as const;
    return "warn" as const;
  }

  return (
    <div className="mt-6 grid gap-5">
      {/* Mobile segmented toggle */}
      <div
        aria-label={strings.activityTitle}
        className="grid grid-cols-2 gap-1 rounded-control bg-surfaceSubtle p-1 lg:hidden"
        role="group"
      >
        <button
          aria-pressed={mobileTab === "alerts"}
          className={`min-h-touch rounded-control px-3 text-sm font-semibold transition-colors ${
            mobileTab === "alerts"
              ? "bg-surface text-ink shadow-card"
              : "text-inkMuted hover:text-ink"
          }`}
          onClick={() => setMobileTab("alerts")}
          type="button"
        >
          {strings.activityTabAlerts}
        </button>
        <button
          aria-pressed={mobileTab === "checks"}
          className={`min-h-touch rounded-control px-3 text-sm font-semibold transition-colors ${
            mobileTab === "checks"
              ? "bg-surface text-ink shadow-card"
              : "text-inkMuted hover:text-ink"
          }`}
          onClick={() => setMobileTab("checks")}
          type="button"
        >
          {strings.activityTabChecks}
        </button>
      </div>

      <div className="grid gap-10 lg:grid-cols-2">
        <section
          aria-labelledby="alert-history-title"
          className={mobileTab === "checks" ? "hidden lg:block" : ""}
        >
          <h2 className="text-xl font-bold tracking-tight text-ink" id="alert-history-title">
            {strings.alertHistoryTitle}
          </h2>
          {activity.alerts.length === 0 ? (
            <div className="mt-4">
              <EmptyState description={strings.alertHistoryEmpty} pose="clear" />
            </div>
          ) : (
            <ol className="mt-4 divide-y divide-line border-t border-line">
              {activity.alerts.map((alert) => (
                <li key={alert.event_id} className="py-4">
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <p className="font-semibold text-ink">
                      {alert.camera_name}: {alert.message}
                    </p>
                    {alert.transition !== "opened" && (
                      <StatusBadge
                        label={strings.alertHistoryTransition(alert.transition)}
                        tone={transitionTone(alert.transition)}
                      />
                    )}
                  </div>
                  <p className="mt-1.5 tabular-nums text-sm text-inkMuted">
                    {formatInHomeTimezone(alert.delivered_at, timeZone)}
                  </p>
                </li>
              ))}
            </ol>
          )}
        </section>

        <section
          aria-labelledby="coverage-check-history-title"
          className={mobileTab === "alerts" ? "hidden lg:block" : ""}
        >
          <h2 className="text-xl font-bold tracking-tight text-ink" id="coverage-check-history-title">
            {strings.coverageCheckHistoryTitle}
          </h2>
          <p className="mt-1.5 text-sm text-inkMuted">{strings.coverageCheckHistoryPrivacy}</p>
          {activity.coverage_checks.length === 0 ? (
            <div className="mt-4">
              <EmptyState description={strings.coverageCheckHistoryEmpty} pose="inspect" />
            </div>
          ) : (
            <ol className="mt-4 divide-y divide-line border-t border-line">
              {activity.coverage_checks.map((check, index) => (
                <li
                  key={`${check.camera_name}-${check.checked_at}-${index}`}
                  className="py-4"
                >
                  <p className="font-semibold text-ink">
                    {check.camera_name}: {check.outcome}
                  </p>
                  <p className="mt-1 tabular-nums text-sm text-inkMuted">
                    {formatInHomeTimezone(check.checked_at, timeZone)}
                  </p>
                </li>
              ))}
            </ol>
          )}
        </section>
      </div>
    </div>
  );
}
