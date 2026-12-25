"use client";

import { useState } from "react";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/Button";
import { InlineAlert } from "@/components/ui/InlineAlert";
import { strings } from "@/strings";

export function PackageWaitingClear({
  homeId,
  onCleared,
  className,
}: {
  homeId: string;
  onCleared: () => void;
  className?: string;
}) {
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  async function clear(): Promise<void> {
    setBusy(true);
    setFailed(false);
    try {
      await api.clearPackageWaiting(homeId);
      onCleared();
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className={className}>
      <Button disabled={busy} onClick={() => void clear()} variant="secondary">
        {busy ? strings.packageClearingAction : strings.packageClearAction}
      </Button>
      {failed && (
        <InlineAlert className="mt-3" role="alert" tone="warn">
          {strings.packageClearError}
        </InlineAlert>
      )}
    </div>
  );
}
