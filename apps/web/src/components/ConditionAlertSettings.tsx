"use client";

import { useEffect, useState, type FormEvent } from "react";
import { api } from "@/lib/api";
import { Card } from "@/components/ui/Card";
import { Button } from "@/components/ui/Button";
import { InlineAlert } from "@/components/ui/InlineAlert";
import { Skeleton } from "@/components/ui/Skeleton";
import { strings } from "@/strings";

type AlertSettings = Awaited<ReturnType<typeof api.conditionAlertSettings>>;

export function ConditionAlertSettings({ homeId }: { homeId: string }) {
  const [value, setValue] = useState<AlertSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let active = true;
    void api
      .conditionAlertSettings(homeId)
      .then((result) => {
        if (active) setValue(result);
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
  }, [homeId]);

  async function save(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    if (value === null || busy || (!value.push_enabled && !value.email_enabled) || !validQuietHours(value)) {
      return;
    }
    setBusy(true);
    setSaved(false);
    setFailed(false);
    try {
      setValue(await api.updateConditionAlertSettings(homeId, value));
      setSaved(true);
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }

  if (loading) {
    return (
      <Card aria-labelledby="condition-alert-settings-title" className="grid gap-3 p-5 sm:p-6">
        <h2 className="text-lg font-bold text-ink" id="condition-alert-settings-title">
          {strings.alertSettingsTitle}
        </h2>
        <span className="sr-only" role="status">{strings.loading}</span>
        <Skeleton className="h-12 w-full" />
        <Skeleton className="h-12 w-full" />
      </Card>
    );
  }

  if (value === null) {
    return (
      <Card aria-labelledby="condition-alert-settings-title" className="p-5 sm:p-6">
        <h2 className="text-lg font-bold text-ink" id="condition-alert-settings-title">
          {strings.alertSettingsTitle}
        </h2>
        <InlineAlert className="mt-4" role="alert" tone="warn">
          {strings.alertSettingsError}
        </InlineAlert>
      </Card>
    );
  }

  function change(update: Partial<AlertSettings>): void {
    setValue((current) => (current === null ? current : { ...current, ...update }));
    setSaved(false);
  }

  return (
    <Card aria-labelledby="condition-alert-settings-title" className="p-5 sm:p-6">
      <h2 className="text-lg font-bold text-ink" id="condition-alert-settings-title">
        {strings.alertSettingsTitle}
      </h2>
      <form
        className="mt-4 grid gap-4"
        onSubmit={(event) => {
          void save(event);
        }}
      >
        <label className="flex min-h-touch cursor-pointer items-center gap-3 rounded-control border border-line bg-surfaceSubtle px-3.5 py-2.5 text-sm font-medium text-ink">
          <input
            checked={value.push_enabled}
            onChange={(event) => change({ push_enabled: event.target.checked })}
            type="checkbox"
          />
          <span>{strings.alertPushLabel}</span>
        </label>
        <label className="flex min-h-touch cursor-pointer items-center gap-3 rounded-control border border-line bg-surfaceSubtle px-3.5 py-2.5 text-sm font-medium text-ink">
          <input
            checked={value.email_enabled}
            disabled={!value.email_verified}
            onChange={(event) => change({ email_enabled: event.target.checked })}
            type="checkbox"
          />
          <span>{strings.alertEmailLabel}</span>
        </label>
        {!value.email_verified && (
          <p className="text-sm text-inkMuted">{strings.alertEmailUnverified}</p>
        )}
        <fieldset className="grid gap-3 rounded-control border border-line bg-surfaceSubtle p-4">
          <legend className="float-left w-full text-sm font-semibold text-ink">
            {strings.alertQuietHoursLabel}
          </legend>
          <label className="flex min-h-touch cursor-pointer items-center gap-3 text-sm font-medium text-ink">
            <input
              checked={value.quiet_hours !== null}
              onChange={(event) =>
                change({ quiet_hours: event.target.checked ? { start: "", end: "" } : null })
              }
              type="checkbox"
            />
            <span>{strings.alertQuietHoursEnable}</span>
          </label>
          {value.quiet_hours !== null && (
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="grid gap-1.5 text-sm font-medium text-ink">
                {strings.alertQuietHoursStart}
                <input
                  className="px-3 tabular-nums"
                  onChange={(event) => {
                    const quietHours = value.quiet_hours;
                    if (quietHours !== null) {
                      change({ quiet_hours: { ...quietHours, start: event.target.value } });
                    }
                  }}
                  type="time"
                  value={value.quiet_hours.start}
                />
              </label>
              <label className="grid gap-1.5 text-sm font-medium text-ink">
                {strings.alertQuietHoursEnd}
                <input
                  className="px-3 tabular-nums"
                  onChange={(event) => {
                    const quietHours = value.quiet_hours;
                    if (quietHours !== null) {
                      change({ quiet_hours: { ...quietHours, end: event.target.value } });
                    }
                  }}
                  type="time"
                  value={value.quiet_hours.end}
                />
              </label>
            </div>
          )}
        </fieldset>
        <label className="grid gap-2 text-sm font-semibold text-ink">
          {strings.alertPackageWait}
          <select
            className="px-3.5 tabular-nums text-base font-normal"
            onChange={(event) => change({ package_wait_hours: Number(event.target.value) })}
            value={value.package_wait_hours}
          >
            {[1, 2, 3, 4, 6, 8, 12, 24].map((hours) => (
              <option key={hours} value={hours}>
                {strings.alertPackageWaitHours(hours)}
              </option>
            ))}
          </select>
        </label>
        <Button
          className="justify-self-start"
          disabled={busy || (!value.push_enabled && !value.email_enabled) || !validQuietHours(value)}
          type="submit"
          variant="primary"
        >
          {busy ? strings.loading : strings.alertSettingsSave}
        </Button>
        {saved && (
          <InlineAlert role="status" tone="ok">
            {strings.alertSettingsSaved}
          </InlineAlert>
        )}
        {failed && (
          <InlineAlert role="alert" tone="warn">
            {strings.alertSettingsError}
          </InlineAlert>
        )}
      </form>
    </Card>
  );
}

function validQuietHours(value: AlertSettings): boolean {
  if (value.quiet_hours === null) return true;
  return (
    /^([01]\d|2[0-3]):[0-5]\d$/.test(value.quiet_hours.start) &&
    /^([01]\d|2[0-3]):[0-5]\d$/.test(value.quiet_hours.end) &&
    value.quiet_hours.start !== value.quiet_hours.end
  );
}
