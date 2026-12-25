"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { Card } from "@/components/ui/Card";
import { Button } from "@/components/ui/Button";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { InlineAlert } from "@/components/ui/InlineAlert";
import { strings } from "@/strings";

export function CameraConsent({ homeId }: { homeId: string }) {
  const [holder, setHolder] = useState<boolean | null>(null);
  const [accepted, setAccepted] = useState<boolean | null>(null);
  const [failed, setFailed] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let active = true;
    void api
      .me()
      .then(async (identity) => {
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
      })
      .catch(() => {
        if (active) setFailed(true);
      });
    return () => {
      active = false;
    };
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
  return (
    <Card aria-labelledby="camera-consent-title" as="article" className="p-5" subtle>
      <h2 className="text-lg font-bold text-ink" id="camera-consent-title">
        {strings.cameraConsentTitle}
      </h2>
      <p className="mt-2 text-sm leading-6 text-inkMuted">{strings.cameraConsentDescription}</p>
      {holder === null && failed ? (
        <InlineAlert className="mt-4" role="alert" tone="danger">
          {strings.cameraConsentError}
        </InlineAlert>
      ) : (
        <>
          <div className="mt-4">
            <StatusBadge
              label={
                accepted === null
                  ? strings.loading
                  : accepted
                    ? strings.cameraConsentEnabled
                    : strings.cameraConsentDisabled
              }
              live="polite"
              tone={accepted === null ? "neutral" : accepted ? "ok" : "warn"}
            />
          </div>
          <Button
            className="mt-4"
            disabled={saving || accepted === null}
            onClick={() => {
              void updateConsent(!accepted);
            }}
            variant={accepted ? "secondary" : "primary"}
          >
            {saving
              ? strings.loading
              : accepted
                ? strings.cameraConsentRevoke
                : strings.cameraConsentGrant}
          </Button>
        </>
      )}
      {failed && holder && (
        <InlineAlert className="mt-3" role="alert" tone="danger">
          {strings.cameraConsentError}
        </InlineAlert>
      )}
    </Card>
  );
}
