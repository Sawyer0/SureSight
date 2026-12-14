"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { strings } from "@/strings";

export function VirtualSensorConsent({ homeId }: { homeId: string }) {
  const [resident, setResident] = useState<boolean | null>(null);
  const [accepted, setAccepted] = useState<boolean | null>(null);
  const [failed, setFailed] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let active = true;
    void api.me().then(async (identity) => {
      const membership = identity.memberships.find(
        (candidate) => candidate.home_id === homeId
          && candidate.role === "holder"
          && candidate.is_person_at_home,
      );
      if (!active || membership === undefined) {
        if (active) setResident(false);
        return;
      }
      setResident(true);
      const consent = await api.virtualSensorConsent(homeId);
      if (active) setAccepted(consent.accepted);
    }).catch(() => { if (active) setFailed(true); });
    return () => { active = false; };
  }, [homeId]);

  async function updateConsent(nextAccepted: boolean) {
    if (!resident) return;
    setSaving(true);
    setFailed(false);
    try {
      const result = await api.setVirtualSensorConsent(homeId, nextAccepted);
      setAccepted(result.accepted);
    } catch {
      setFailed(true);
    } finally {
      setSaving(false);
    }
  }

  if (resident === false) return null;
  return <article className="card p-6" aria-labelledby="virtual-sensor-consent-title">
    <h2 id="virtual-sensor-consent-title" className="text-xl font-bold">{strings.virtualSensorConsentTitle}</h2>
    <p className="mt-3 text-sm text-slate-700">{strings.virtualSensorConsentDescription}</p>
    {resident === null && failed
      ? <p className="mt-4 text-sm text-slate-600" role="alert">{strings.virtualSensorConsentError}</p>
      : <>
        <p className="mt-4 rounded-lg bg-accentSoft px-4 py-3 font-semibold" role="status" aria-live="polite">
          {accepted === null ? strings.loading : accepted ? strings.virtualSensorConsentEnabled : strings.virtualSensorConsentDisabled}
        </p>
        <button className="button button-primary mt-4" type="button" disabled={saving || accepted === null}
          onClick={() => { void updateConsent(!accepted); }}>
          {saving ? strings.loading : accepted ? strings.virtualSensorConsentRevoke : strings.virtualSensorConsentGrant}
        </button>
      </>}
    {failed && resident && <p className="mt-3 text-sm text-danger" role="alert">{strings.virtualSensorConsentError}</p>}
  </article>;
}
