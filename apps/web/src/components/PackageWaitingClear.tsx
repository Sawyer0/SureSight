"use client";

import { useState } from "react";
import { clearPackageWaiting } from "@/lib/package-waiting";

const CLEAR_LABEL = "Clear Package Waiting";
const CLEARING_LABEL = "Clearing…";
const CLEAR_ERROR = "Package Waiting could not be cleared. Try again.";

export function PackageWaitingClear({
  homeId,
  onCleared,
}: {
  homeId: string;
  onCleared: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  async function clear(): Promise<void> {
    setBusy(true);
    setFailed(false);
    try {
      await clearPackageWaiting(homeId);
      onCleared();
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }

  return <div className="mt-4">
    <button className="button button-secondary" type="button" disabled={busy} onClick={() => void clear()}>
      {busy ? CLEARING_LABEL : CLEAR_LABEL}
    </button>
    {failed && <p className="mt-2 text-warning" role="alert">{CLEAR_ERROR}</p>}
  </div>;
}
