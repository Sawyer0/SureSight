"use client";

import { useEffect, useState, type FormEvent } from "react";
import { api } from "@/lib/api";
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
    void api.conditionAlertSettings(homeId).then((result) => {
      if (active) setValue(result);
    }).catch(() => {
      if (active) setFailed(true);
    }).finally(() => {
      if (active) setLoading(false);
    });
    return () => { active = false; };
  }, [homeId]);

  async function save(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    if (value === null || busy || (!value.push_enabled && !value.email_enabled) || !validQuietHours(value)) return;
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

  if (loading) return <section className="card p-6" aria-labelledby="condition-alert-settings-title">
    <h2 id="condition-alert-settings-title" className="text-lg font-bold">{strings.alertSettingsTitle}</h2>
    <p role="status" className="mt-3">{strings.loading}</p>
  </section>;
  if (value === null) return <section className="card p-6" aria-labelledby="condition-alert-settings-title">
    <h2 id="condition-alert-settings-title" className="text-lg font-bold">{strings.alertSettingsTitle}</h2>
    <p role="alert" className="mt-3 text-warning">{strings.alertSettingsError}</p>
  </section>;

  function change(update: Partial<AlertSettings>): void {
    setValue((current) => current === null ? current : { ...current, ...update });
    setSaved(false);
  }

  return <section className="card p-6" aria-labelledby="condition-alert-settings-title">
    <h2 id="condition-alert-settings-title" className="text-lg font-bold">{strings.alertSettingsTitle}</h2>
    <form className="mt-4 grid gap-4" onSubmit={(event) => { void save(event); }}>
      <label className="flex items-center gap-3 text-sm">
        <input type="checkbox" checked={value.push_enabled}
          onChange={(event) => change({ push_enabled: event.target.checked })} />
        {strings.alertPushLabel}
      </label>
      <label className="flex items-center gap-3 text-sm">
        <input type="checkbox" checked={value.email_enabled} disabled={!value.email_verified}
          onChange={(event) => change({ email_enabled: event.target.checked })} />
        {strings.alertEmailLabel}
      </label>
      {!value.email_verified && <p className="text-sm text-slate-600">{strings.alertEmailUnverified}</p>}
      <fieldset className="grid gap-3 rounded border border-slate-200 p-4">
        <legend className="px-1 text-sm font-semibold">{strings.alertQuietHoursLabel}</legend>
        <label className="flex items-center gap-3 text-sm">
          <input type="checkbox" checked={value.quiet_hours !== null}
            onChange={(event) => change({ quiet_hours: event.target.checked
              ? { start: "", end: "" } : null })} />
          {strings.alertQuietHoursEnable}
        </label>
        {value.quiet_hours !== null && <div className="grid gap-3 sm:grid-cols-2">
          <label className="grid gap-1 text-sm">{strings.alertQuietHoursStart}
            <input type="time" value={value.quiet_hours.start}
              onChange={(event) => {
                const quietHours = value.quiet_hours;
                if (quietHours !== null) change({ quiet_hours: { ...quietHours, start: event.target.value } });
              }} />
          </label>
          <label className="grid gap-1 text-sm">{strings.alertQuietHoursEnd}
            <input type="time" value={value.quiet_hours.end}
              onChange={(event) => {
                const quietHours = value.quiet_hours;
                if (quietHours !== null) change({ quiet_hours: { ...quietHours, end: event.target.value } });
              }} />
          </label>
        </div>}
      </fieldset>
      <label className="grid gap-2 text-sm font-semibold">
        {strings.alertPackageWait}
        <select value={value.package_wait_hours} onChange={(event) => change({ package_wait_hours: Number(event.target.value) })}>
          {[1, 2, 3, 4, 6, 8, 12, 24].map((hours) => <option key={hours} value={hours}>{strings.alertPackageWaitHours(hours)}</option>)}
        </select>
      </label>
      <button className="button button-primary justify-self-start" type="submit"
        disabled={busy || (!value.push_enabled && !value.email_enabled) || !validQuietHours(value)}>
        {busy ? strings.loading : strings.alertSettingsSave}
      </button>
      {saved && <p role="status">{strings.alertSettingsSaved}</p>}
      {failed && <p role="alert" className="text-warning">{strings.alertSettingsError}</p>}
    </form>
  </section>;
}

function validQuietHours(value: AlertSettings): boolean {
  if (value.quiet_hours === null) return true;
  return /^([01]\d|2[0-3]):[0-5]\d$/.test(value.quiet_hours.start)
    && /^([01]\d|2[0-3]):[0-5]\d$/.test(value.quiet_hours.end)
    && value.quiet_hours.start !== value.quiet_hours.end;
}
