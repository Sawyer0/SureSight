"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { Card } from "@/components/ui/Card";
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
      <div aria-live="polite" className="mt-6 grid gap-5 lg:grid-cols-2" role="status">
        <span className="sr-only">{strings.loading}</span>
        <Card className="grid gap-3 p-6">
          <Skeleton className="h-6 w-48" />
          <Skeleton className="h-16 w-full" />
          <Skeleton className="h-16 w-full" />
        </Card>
        <Card className="hidden gap-3 p-6 lg:grid">
          <Skeleton className="h-6 w-48" />
          <Skeleton className="h-16 w-full" />
          <Skeleton className="h-16 w-full" />
        </Card>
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
        role="tablist"
      >
        <button
          aria-selected={mobileTab === "alerts"}
          className={`min-h-touch rounded-control px-3 text-sm font-semibold transition-colors ${
            mobileTab === "alerts"
              ? "bg-surface text-ink shadow-card"
              : "text-inkMuted hover:text-ink"
          }`}
          onClick={() => setMobileTab("alerts")}
          role="tab"
          type="button"
        >
          {strings.activityTabAlerts}
        </button>
        <button
          aria-selected={mobileTab === "checks"}
          className={`min-h-touch rounded-control px-3 text-sm font-semibold transition-colors ${
            mobileTab === "checks"
              ? "bg-surface text-ink shadow-card"
              : "text-inkMuted hover:text-ink"
          }`}
          onClick={() => setMobileTab("checks")}
          role="tab"
          type="button"
        >
          {strings.activityTabChecks}
        </button>
      </div>

      <div className="grid gap-5 lg:grid-cols-2">
        <Card
          aria-labelledby="alert-history-title"
          className={`p-5 sm:p-6 ${mobileTab === "checks" ? "hidden lg:block" : ""}`}
        >
          <h2 className="text-xl font-bold text-ink" id="alert-history-title">
            {strings.alertHistoryTitle}
          </h2>
          {activity.alerts.length === 0 ? (
            <div className="mt-4">
              <EmptyState description={strings.alertHistoryEmpty} pose="clear" />
            </div>
          ) : (
            <ol className="mt-4 grid gap-3">
              {activity.alerts.map((alert) => (
                <li
                  key={alert.event_id}
                  className="rounded-control border border-line bg-surfaceSubtle p-4"
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <p className="font-semibold text-ink">
                      {alert.camera_name}: {alert.message}
                    </p>
                    <StatusBadge
                      label={strings.alertHistoryTransition(alert.transition)}
                      tone={transitionTone(alert.transition)}
                    />
                  </div>
                  <p className="mt-2 tabular-nums text-sm text-inkMuted">
                    {formatInHomeTimezone(alert.delivered_at, timeZone)} · {alert.channel}
                  </p>
                </li>
              ))}
            </ol>
          )}
        </Card>

        <Card
          aria-labelledby="coverage-check-history-title"
          className={`p-5 sm:p-6 ${mobileTab === "alerts" ? "hidden lg:block" : ""}`}
        >
          <h2 className="text-xl font-bold text-ink" id="coverage-check-history-title">
            {strings.coverageCheckHistoryTitle}
          </h2>
          <p className="mt-2 text-sm text-inkMuted">{strings.coverageCheckHistoryPrivacy}</p>
          {activity.coverage_checks.length === 0 ? (
            <div className="mt-4">
              <EmptyState description={strings.coverageCheckHistoryEmpty} pose="inspect" />
            </div>
          ) : (
            <ol className="mt-4 grid gap-3">
              {activity.coverage_checks.map((check, index) => (
                <li
                  key={`${check.camera_name}-${check.checked_at}-${index}`}
                  className="rounded-control border border-line bg-surfaceSubtle p-4"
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
        </Card>
      </div>
    </div>
  );
}
