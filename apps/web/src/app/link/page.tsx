"use client";

import { Suspense, useCallback, useEffect, useMemo, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import Link from "next/link";
import { api } from "@/lib/api";
import { Button, buttonClasses } from "@/components/ui/Button";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { Icon } from "@/components/ui/Icon";
import { Mascot } from "@/components/ui/Mascot";
import { InlineAlert } from "@/components/ui/InlineAlert";
import { strings } from "@/strings";

type CameraOption = {
  device_id: string;
  name: string;
  location_id: string;
  subscription_covered: boolean;
};
type ManagedCameraOption = CameraOption & {
  added_to_suresight: boolean;
};

export default function LinkPage() {
  return (
    <Suspense
      fallback={
        <main className="page-shell py-8 sm:py-12">
          <div aria-labelledby="link-title" className="mx-auto max-w-xl">
            <h1 className="text-3xl font-bold tracking-tight text-ink" id="link-title">
              {strings.linkTitle}
            </h1>
            <p className="mt-4 text-base leading-7 text-inkMuted">{strings.ringSelectionLoading}</p>
          </div>
        </main>
      }
    >
      <LinkPageContent />
    </Suspense>
  );
}

function LinkPageContent() {
  const router = useRouter();
  const params = useSearchParams();
  const search = params.toString();
  const returnTo = `/link${search ? `?${search}` : ""}`;
  const manualSignInHref = `/login?returnTo=${encodeURIComponent(returnTo)}`;
  const timeValue = params.get("time");
  const nonce = params.get("nonce");
  const time = useMemo(() => timeValue !== null && /^\d+$/.test(timeValue) ? Number(timeValue) : null, [timeValue]);
  const stagedSelection = time !== null || nonce !== null;
  const canUseEmailFallback = time !== null && nonce !== null && nonce.length > 0;
  const [homeId, setHomeId] = useState<string | null>(null);
  const [cameras, setCameras] = useState<CameraOption[]>([]);
  const [camerasLoaded, setCamerasLoaded] = useState(false);
  const [managedCameras, setManagedCameras] = useState<ManagedCameraOption[]>([]);
  const [notConnected, setNotConnected] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [cameraRetrying, setCameraRetrying] = useState(false);
  const [complete, setComplete] = useState(false);

  const handleLoadError = useCallback((loadError: unknown, fallback: string, isActive: boolean, redirectUnauthorized: boolean) => {
    if (!isActive) return;
    if (redirectUnauthorized && api.httpStatus(loadError) === 401) {
      const returnTo = `/link${search ? `?${search}` : ""}`;
      router.replace(`/login?returnTo=${encodeURIComponent(returnTo)}`);
      return;
    }
    setError(fallback);
  }, [router, search]);

  useEffect(() => {
    let active = true;
    if (time === null && nonce === null) {
      setNotConnected(false);
      void api.homeStatus().then((status) => {
        if (!active) return;
        setHomeId(status.homeId);
        return api.ringManagedCameraCandidates(status.homeId).then((result) => {
          if (active) setManagedCameras(result.cameras);
        });
      }).catch((loadError: unknown) => {
        if (!active) return;
        if (api.httpStatus(loadError) === 404) {
          setNotConnected(true);
          return;
        }
        handleLoadError(loadError, strings.ringManagedLoadError, active, true);
      });
      return () => { active = false; };
    }
    if (time === null || nonce === null || nonce.length === 0) {
      setError(strings.ringSelectionMissing);
      return () => { active = false; };
    }
    setCamerasLoaded(false);
    void api.ringPasswordlessSession(time, nonce).then(() => api.homeStatus()).then((status) => {
      if (!active) return;
      setHomeId(status.homeId);
      return api.ringCameraCandidates(status.homeId, time, nonce).then((result) => {
        if (!active) return;
        setCameras(result.cameras);
        setCamerasLoaded(true);
        const firstLocation = result.cameras[0]?.location_id;
        setSelected(result.cameras
          .filter((camera) => camera.location_id === firstLocation)
          .map((camera) => camera.device_id));
      });
    }).catch((loadError: unknown) => handleLoadError(loadError, strings.ringSelectionLoadError, active, false));
    return () => { active = false; };
  }, [handleLoadError, nonce, time]);

  async function submit() {
    if (homeId === null || time === null || nonce === null || selected.length === 0) return;
    setBusy(true);
    setError("");
    try {
      await api.completeRingLink(homeId, time, nonce, selected);
      setComplete(true);
    } catch {
      setError(strings.ringSelectionSubmitError);
    } finally {
      setBusy(false);
    }
  }

  async function retryCameraDiscovery() {
    if (homeId === null || time === null || nonce === null || cameraRetrying) return;
    setCameraRetrying(true);
    setError("");
    try {
      const result = await api.ringCameraCandidates(homeId, time, nonce);
      setCameras(result.cameras);
      setCamerasLoaded(true);
      const firstLocation = result.cameras[0]?.location_id;
      setSelected(result.cameras
        .filter((camera) => camera.location_id === firstLocation)
        .map((camera) => camera.device_id));
    } catch {
      setError(strings.ringSelectionLoadError);
    } finally {
      setCameraRetrying(false);
    }
  }

  async function addManagedCamera(deviceId: string) {
    if (homeId === null) return;
    setBusy(true);
    setError("");
    try {
      await api.addRingCamera(homeId, deviceId);
      setManagedCameras((current) => current.map((camera) => camera.device_id === deviceId
        ? { ...camera, added_to_suresight: true } : camera));
    } catch {
      setError(strings.ringManagedAddError);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="page-shell py-8 sm:py-12">
      <div aria-labelledby="link-title" className="mx-auto max-w-xl">
        <div className="flex flex-col items-center text-center">
          <Mascot decorative pose="lantern" size={144} />
          <h1 className="mt-4 text-3xl font-bold tracking-tight text-ink sm:text-4xl" id="link-title">
            {strings.linkTitle}
          </h1>
          <p className="mt-3 max-w-md text-base leading-7 text-inkMuted">{strings.linkDescription}</p>
          <a
            className={buttonClasses("primary", "mt-6 w-full rounded-pill px-7 sm:w-auto")}
            href={strings.linkStartUrl}
            rel="noopener noreferrer"
            target="_blank"
          >
            <Icon name="link" size={18} />
            {strings.linkStart}
          </a>
          <p className="mt-3 text-sm text-inkMuted">{strings.linkNotice}</p>
          {(notConnected || (stagedSelection && error !== "" && canUseEmailFallback)) && (
            <p className="mt-2 text-sm text-inkMuted">
              {strings.createAccountHelp} <Link className="font-semibold text-accent underline-offset-4 hover:underline" href={`/login?mode=create&returnTo=${encodeURIComponent(returnTo)}`}>{strings.createAccount}</Link>
            </p>
          )}
        </div>

        {time === null && nonce === null && (
          <div className="mt-10 border-t border-line pt-7">
            <h2 className="text-xl font-bold text-ink">{strings.ringManagedTitle}</h2>
            {notConnected && (
              <p className="mt-2.5 text-sm leading-6 text-inkMuted">
                {strings.ringManagedNotConnected}
              </p>
            )}
            {managedCameras.length === 0 && !error && !notConnected && (
              <p className="mt-3 text-sm text-inkMuted">{strings.ringSelectionLoading}</p>
            )}
            <ul className="mt-4 divide-y divide-line">
              {managedCameras.map((camera) => (
                <li
                  className="flex flex-wrap items-center justify-between gap-3 py-4"
                  key={camera.device_id}
                >
                  <span className="font-semibold text-ink">{camera.name}</span>
                  {camera.added_to_suresight ? (
                    <StatusBadge label={strings.ringManagedAdded} tone="ok" />
                  ) : (
                    <span className="flex flex-wrap items-center gap-3">
                      <StatusBadge label={strings.ringManagedNotAdded} tone="neutral" />
                      {camera.subscription_covered ? (
                        <Button
                          disabled={busy}
                          onClick={() => void addManagedCamera(camera.device_id)}
                          variant="primary"
                        >
                          {strings.ringManagedAdd}
                        </Button>
                      ) : (
                        <a
                          className={buttonClasses("secondary")}
                          href={strings.ringDeviceAccessHelpUrl}
                          rel="noopener noreferrer"
                          target="_blank"
                        >
                          {strings.ringManagedCoverageAction}
                        </a>
                      )}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}

        {stagedSelection && !complete && (
          <div className="mt-10 border-t border-line pt-7">
            <h2 className="text-xl font-bold text-ink">{strings.ringSelectionTitle}</h2>
            <p className="mt-1.5 text-sm text-inkMuted">{strings.ringSelectionOneLocation}</p>
            {cameras.length === 0 && !error && !camerasLoaded && (
              <p className="mt-3 text-sm text-inkMuted">{strings.ringSelectionLoading}</p>
            )}
            {cameras.length === 0 && !error && camerasLoaded && (
              <p className="mt-3 text-sm text-inkMuted">{strings.ringSelectionNoCameras}</p>
            )}
            {cameras.length === 0 && camerasLoaded && (
              <Button
                className="mt-4"
                disabled={cameraRetrying}
                onClick={() => void retryCameraDiscovery()}
                variant="secondary"
              >
                {cameraRetrying ? strings.ringSelectionLoading : strings.retry}
              </Button>
            )}
            <fieldset className="mt-4 divide-y divide-line" disabled={busy || complete}>
              <legend className="sr-only">{strings.ringSelectionTitle}</legend>
              {cameras.map((camera) => (
                <label
                  key={camera.device_id}
                  className="flex min-h-touch cursor-pointer items-center gap-3 py-4 font-medium text-ink transition-colors hover:text-accent"
                >
                  <input
                    checked={selected.includes(camera.device_id)}
                    onChange={(event) =>
                      setSelected((current) => {
                        if (!event.target.checked) {
                          return current.filter((id) => id !== camera.device_id);
                        }
                        const selectedLocation = cameras.find((item) =>
                          current.includes(item.device_id),
                        )?.location_id;
                        return selectedLocation === undefined ||
                          selectedLocation === camera.location_id
                          ? [...current, camera.device_id]
                          : [camera.device_id];
                      })
                    }
                    type="checkbox"
                  />
                  <span>
                    {camera.name}
                    {!camera.subscription_covered && (
                      <span className="mt-1 block text-sm font-normal text-inkMuted">
                        {strings.ringSelectionUncovered}
                      </span>
                    )}
                  </span>
                </label>
              ))}
            </fieldset>
            {cameras.length > 0 && (
              <Button
                className="mt-6 w-full sm:w-auto"
                disabled={busy || selected.length === 0}
                onClick={() => void submit()}
                variant="primary"
              >
                {busy ? strings.ringSelectionSaving : strings.ringSelectionConfirm}
              </Button>
            )}
          </div>
        )}

        {complete && (
          <InlineAlert className="mt-6" role="status" tone="ok">
            {strings.ringSelectionComplete}
          </InlineAlert>
        )}

        {error && (
          <InlineAlert className="mt-5" role="alert" tone="danger">
            {error}
          </InlineAlert>
        )}

        {canUseEmailFallback && error && (
          <a className={buttonClasses("secondary", "mt-3 w-full sm:w-auto")} href={manualSignInHref}>
            {strings.ringPasswordlessFallback}
          </a>
        )}
      </div>
    </main>
  );
}
