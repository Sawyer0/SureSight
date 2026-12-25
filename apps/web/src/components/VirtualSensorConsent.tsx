"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { Card } from "@/components/ui/Card";
import { Button } from "@/components/ui/Button";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { InlineAlert } from "@/components/ui/InlineAlert";
import { strings } from "@/strings";

export function VirtualSensorConsent({ homeId }: { homeId: string }) {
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
        const consent = await api.virtualSensorConsent(homeId);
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
      const result = await api.setVirtualSensorConsent(homeId, nextAccepted);
      setAccepted(result.accepted);
    } catch {
      setFailed(true);
    } finally {
      setSaving(false);
    }
  }

  if (holder === false) return null;
  return (
    <Card aria-labelledby="virtual-sensor-consent-title" as="article" className="p-5" subtle>
      <h2 className="text-lg font-bold text-ink" id="virtual-sensor-consent-title">
        {strings.virtualSensorConsentTitle}
      </h2>
      <p className="mt-2 text-sm leading-6 text-inkMuted">
        {strings.virtualSensorConsentDescription}
      </p>
      {holder === null && failed ? (
        <InlineAlert className="mt-4" role="alert" tone="danger">
          {strings.virtualSensorConsentError}
        </InlineAlert>
      ) : (
        <>
          <div className="mt-4">
            <StatusBadge
              label={
                accepted === null
                  ? strings.loading
                  : accepted
                    ? strings.virtualSensorConsentEnabled
                    : strings.virtualSensorConsentDisabled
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
                ? strings.virtualSensorConsentRevoke
                : strings.virtualSensorConsentGrant}
          </Button>
        </>
      )}
      {failed && holder && (
        <InlineAlert className="mt-3" role="alert" tone="danger">
          {strings.virtualSensorConsentError}
        </InlineAlert>
      )}
    </Card>
  );
}
