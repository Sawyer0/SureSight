"use client";

import { useEffect, useState } from "react";
import { api, type Confirmation } from "@/lib/api";
import { Button } from "@/components/ui/Button";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { InlineAlert } from "@/components/ui/InlineAlert";
import { Skeleton } from "@/components/ui/Skeleton";
import { getConfirmationTone } from "@/shared/status";
import { formatInHomeTimezone } from "@/shared/format";
import { strings } from "@/strings";

type ConfirmationViewProps = { id: string };

export function ConfirmationView({ id }: ConfirmationViewProps) {
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let active = true;
    void api
      .confirmation(id)
      .then((value) => {
        if (active) setConfirmation(value);
      })
      .catch(() => {
        if (active) setFailed(true);
      });
    return () => {
      active = false;
    };
  }, [id]);

  async function respond(action: "accept" | "decline"): Promise<void> {
    setBusy(true);
    setMessage(null);
    try {
      await api.respondToConfirmation(id, action);
      setMessage(null);
      setConfirmation((current) =>
        current === null
          ? current
          : { ...current, status: action === "accept" ? "approved" : "declined" },
      );
    } catch {
      setMessage(strings.confirmError);
    } finally {
      setBusy(false);
    }
  }

  if (failed) {
    return (
      <div className="mt-6">
        <InlineAlert live="assertive" role="status" tone="warn">
          {strings.loginRequired}
        </InlineAlert>
      </div>
    );
  }

  if (confirmation === null) {
    return (
      <div aria-live="polite" className="mt-6 grid gap-3" role="status">
        <span className="sr-only">{strings.loading}</span>
        <Skeleton className="h-6 w-3/4" />
        <Skeleton className="h-20 w-full" />
        <Skeleton className="h-12 w-48" />
      </div>
    );
  }

  const active = confirmation.status === "pending";

  return (
    <div className="mt-5">
      <p className="text-lg leading-7 text-ink">{confirmation.summary}</p>
      <dl className="mt-5 grid gap-4 rounded-control border border-line bg-surfaceSubtle p-4 text-sm sm:grid-cols-2">
        <div>
          <dt className="font-semibold text-inkMuted">{strings.requestedBy}</dt>
          <dd className="mt-1 font-medium text-ink">{confirmation.requestedBy}</dd>
        </div>
        <div>
          <dt className="font-semibold text-inkMuted">{strings.expires}</dt>
          <dd className="mt-1 tabular-nums font-medium text-ink">
            {formatInHomeTimezone(confirmation.expiresAt, confirmation.timezone)}
          </dd>
        </div>
      </dl>

      <div className="mt-4 flex items-center gap-2 text-sm text-inkMuted">
        <span>{strings.status}:</span>
        <StatusBadge
          label={confirmation.status}
          tone={getConfirmationTone(confirmation.status)}
        />
      </div>

      {active ? (
        <div className="mt-7 flex flex-col gap-3 sm:flex-row">
          <Button
            className="w-full sm:w-auto"
            disabled={busy}
            onClick={() => {
              void respond("accept");
            }}
            variant="primary"
          >
            {strings.confirmAccept}
          </Button>
          <Button
            className="w-full sm:w-auto"
            disabled={busy}
            onClick={() => {
              void respond("decline");
            }}
            variant="danger"
          >
            {strings.confirmDecline}
          </Button>
        </div>
      ) : (
        <InlineAlert
          className="mt-5"
          role="status"
          tone={
            confirmation.status === "expired" || confirmation.status === "superseded"
              ? "warn"
              : confirmation.status === "declined"
                ? "danger"
                : "ok"
          }
        >
          {confirmation.status === "expired"
            ? strings.confirmExpired
            : confirmation.status === "superseded"
              ? strings.confirmSuperseded
              : strings.confirmSuccess}
        </InlineAlert>
      )}

      {message !== null && (
        <InlineAlert className="mt-4" live="polite" role="status" tone="warn">
          {message}
        </InlineAlert>
      )}
    </div>
  );
}
