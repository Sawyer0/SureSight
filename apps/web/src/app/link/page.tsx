"use client";

import { Suspense, useCallback, useEffect, useMemo, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { api } from "@/lib/api";
import { strings } from "@/strings";

type CameraOption = { device_id: string; name: string; location_id: string };
type ManagedCameraOption = CameraOption & {
  added_to_suresight: boolean;
  subscription_covered: boolean;
};

export default function LinkPage() {
  return <Suspense fallback={<main className="page-shell py-10 sm:py-16">
    <section aria-labelledby="link-title" className="card mx-auto max-w-2xl p-6 sm:p-10">
      <h1 className="text-3xl font-bold" id="link-title">{strings.linkTitle}</h1>
      <p className="mt-4 text-base leading-7 text-slate-600">{strings.ringSelectionLoading}</p>
    </section>
  </main>}>
    <LinkPageContent />
  </Suspense>;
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
  const [managedCameras, setManagedCameras] = useState<ManagedCameraOption[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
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
      void api.homeStatus().then((status) => {
        if (!active) return;
        setHomeId(status.homeId);
        return api.ringManagedCameraCandidates(status.homeId).then((result) => {
          if (active) setManagedCameras(result.cameras);
        });
      }).catch((loadError: unknown) => handleLoadError(loadError, strings.ringManagedLoadError, active, true));
      return () => { active = false; };
    }
    if (time === null || nonce === null || nonce.length === 0) {
      setError(strings.ringSelectionMissing);
      return () => { active = false; };
    }
    void api.ringPasswordlessSession(time, nonce).then(() => api.homeStatus()).then((status) => {
      if (!active) return;
      setHomeId(status.homeId);
      return api.ringCameraCandidates(status.homeId, time, nonce).then((result) => {
        if (!active) return;
        setCameras(result.cameras);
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

  return <main className="page-shell py-10 sm:py-16"><section aria-labelledby="link-title" className="card mx-auto max-w-2xl p-6 sm:p-10">
    <p className="text-sm font-bold uppercase tracking-[0.14em] text-accent">{strings.brand}</p>
    <h1 className="mt-3 text-3xl font-bold" id="link-title">{strings.linkTitle}</h1>
    <p className="mt-4 text-base leading-7 text-slate-600">{strings.linkDescription}</p>
    <a className="button button-primary mt-5 inline-flex" href={strings.linkStartUrl}
      rel="noopener noreferrer" target="_blank">{strings.linkStart}</a>
    {time === null && nonce === null && <>
      <h2 className="mt-7 text-xl font-semibold">{strings.ringManagedTitle}</h2>
      {managedCameras.length === 0 && !error && <p className="mt-3 text-sm text-slate-600">{strings.ringSelectionLoading}</p>}
      <ul className="mt-4 space-y-3">
        {managedCameras.map((camera) => <li className="flex items-center justify-between gap-3 rounded-lg border p-3" key={camera.device_id}>
          <span>{camera.name}</span>
          {camera.added_to_suresight
            ? <span>{strings.ringManagedAdded}</span>
            : <span className="flex flex-wrap items-center gap-3">
              <span>{strings.ringManagedNotAdded}</span>
              {camera.subscription_covered
                ? <button className="button button-primary" type="button" disabled={busy} onClick={() => void addManagedCamera(camera.device_id)}>{strings.ringManagedAdd}</button>
                : <a href={strings.ringDeviceAccessHelpUrl} rel="noopener noreferrer" target="_blank">{strings.ringManagedCoverageAction}</a>}
            </span>}
        </li>)}
      </ul>
    </>}
    {stagedSelection && !complete && <>
      <h2 className="mt-7 text-xl font-semibold">{strings.ringSelectionTitle}</h2>
      <p className="mt-2 text-sm text-slate-600">{strings.ringSelectionOneLocation}</p>
      {cameras.length === 0 && !error && <p className="mt-3 text-sm text-slate-600">{strings.ringSelectionLoading}</p>}
      <fieldset className="mt-4 space-y-3" disabled={busy || complete}>
        <legend className="sr-only">{strings.ringSelectionTitle}</legend>
        {cameras.map((camera) => <label className="flex items-center gap-3 rounded-lg border p-3" key={camera.device_id}>
          <input type="checkbox" checked={selected.includes(camera.device_id)} onChange={(event) => setSelected((current) => {
            if (!event.target.checked) return current.filter((id) => id !== camera.device_id);
            const selectedLocation = cameras.find((item) => current.includes(item.device_id))?.location_id;
            return selectedLocation === undefined || selectedLocation === camera.location_id
              ? [...current, camera.device_id]
              : [camera.device_id];
          })} />
          <span>{camera.name}</span>
        </label>)}
      </fieldset>
      {cameras.length > 0 && <button className="button button-primary mt-6 w-full sm:w-auto" type="button" disabled={busy || selected.length === 0} onClick={() => void submit()}>{busy ? strings.ringSelectionSaving : strings.ringSelectionConfirm}</button>}
    </>}
    {complete && <p className="mt-6 rounded-xl bg-accentSoft p-4 text-sm" role="status">{strings.ringSelectionComplete}</p>}
    {error && <p className="mt-5 text-sm text-red-700" role="alert">{error}</p>}
    {canUseEmailFallback && error && <a className="button button-secondary mt-3 inline-flex" href={manualSignInHref}>{strings.ringPasswordlessFallback}</a>}
    <p className="mt-5 rounded-xl bg-accentSoft p-4 text-sm leading-6 text-ink" role="status">{strings.linkNotice}</p>
  </section></main>;
}
