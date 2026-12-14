"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { strings } from "@/strings";

export function CameraConsent({ homeId }: { homeId: string }) {
  const [holder, setHolder] = useState<boolean | null>(null);
  const [accepted, setAccepted] = useState<boolean | null>(null);
  const [failed, setFailed] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let active = true;
    void api.me().then(async (identity) => {
      const membership = identity.memberships.find(
        (candidate) => candidate.home_id === homeId && candidate.role === "holder",
      );
      if (!active || membership === undefined) {
        if (active) setHolder(false);
        return;
      }
      setHolder(true);
      const consent = await api.cameraConsent(homeId);
      if (active) setAccepted(consent.accepted);
    }).catch(() => { if (active) setFailed(true); });
    return () => { active = false; };
  }, [homeId]);

  async function updateConsent(nextAccepted: boolean) {
    if (!holder) return;
    setSaving(true);
    setFailed(false);
    try {
      const result = await api.setCameraConsent(homeId, nextAccepted);
      setAccepted(result.accepted);
    } catch {
      setFailed(true);
    } finally {
      setSaving(false);
    }
  }

  if (holder === false) return null;
  return <article className="card p-6" aria-labelledby="camera-consent-title">
    <h2 id="camera-consent-title" className="text-xl font-bold">{strings.cameraConsentTitle}</h2>
    <p className="mt-3 text-sm text-slate-700">{strings.cameraConsentDescription}</p>
    {holder === null && failed
      ? <p className="mt-4 text-sm text-slate-600" role="alert">{strings.cameraConsentError}</p>
      : <>
        <p className="mt-4 rounded-lg bg-accentSoft px-4 py-3 font-semibold" role="status" aria-live="polite">
          {accepted === null ? strings.loading : accepted ? strings.cameraConsentEnabled : strings.cameraConsentDisabled}
        </p>
        <button className="button button-primary mt-4" type="button" disabled={saving || accepted === null}
          onClick={() => { void updateConsent(!accepted); }}>
          {saving ? strings.loading : accepted ? strings.cameraConsentRevoke : strings.cameraConsentGrant}
        </button>
      </>}
    {failed && holder && <p className="mt-3 text-sm text-danger" role="alert">{strings.cameraConsentError}</p>}
  </article>;
}
