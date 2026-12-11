"use client";

import { useCallback, useEffect, useState } from "react";
import { api, type CameraVirtualSensorChange, type PackageCamera } from "@/lib/api";
import { LiveCameraView, type NormalizedCrop } from "@/components/LiveCameraView";
import { strings } from "@/strings";

type ViewState = "connecting" | "live" | "failed" | "ended";

function cropDraft(value: NormalizedCrop | null): [string, string, string, string] {
  if (value === null) return ["", "", "", ""];
  return value.map((coordinate) => String(Math.round(coordinate * 100))) as [
    string,
    string,
    string,
    string,
  ];
}

function cropFromDraft(
  values: [string, string, string, string],
): NormalizedCrop | null {
  if (values.some((value) => value.trim() === "")) return null;
  const left = Number(values[0]);
  const top = Number(values[1]);
  const right = Number(values[2]);
  const bottom = Number(values[3]);
  if (
    ![left, top, right, bottom].every((value) => Number.isFinite(value) && value >= 0 && value <= 100)
    || left >= right || top >= bottom
  ) return null;
  return [left / 100, top / 100, right / 100, bottom / 100];
}

function sameCrop(left: NormalizedCrop | null, right: NormalizedCrop | null): boolean {
  if (left === null || right === null) return left === right;
  return left.every((coordinate, index) => {
    const other = right[index];
    return other !== undefined && Math.abs(coordinate - other) < 0.0001;
  });
}

export function PackageWatchSetup({ homeId }: { homeId: string }) {
  const [cameras, setCameras] = useState<PackageCamera[]>([]);
  const [cameraId, setCameraId] = useState("");
  const [crop, setCrop] = useState<NormalizedCrop | null>(null);
  const [draft, setDraft] = useState<[string, string, string, string]>(["", "", "", ""]);
  const [packageEnabled, setPackageEnabled] = useState(false);
  const [isSolar, setIsSolar] = useState(false);
  const [ticket, setTicket] = useState<string | null>(null);
  const [viewState, setViewState] = useState<ViewState | "idle">("idle");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(false);
  const [accessDenied, setAccessDenied] = useState(false);
  const [consentRequired, setConsentRequired] = useState(false);
  const [confirmationId, setConfirmationId] = useState<string | null>(null);

  const selectCamera = useCallback((camera: PackageCamera) => {
    setCameraId(camera.deviceId);
    setPackageEnabled(camera.packageWatchEnabled);
    setIsSolar(camera.isSolar);
    setCrop(camera.packageCropBbox);
    setDraft(cropDraft(camera.packageCropBbox));
    setTicket(null);
    setViewState("idle");
    setConfirmationId(null);
  }, []);

  useEffect(() => {
    let active = true;
    async function loadCameras(): Promise<void> {
      try {
        const identity = await api.me();
        const membership = identity.memberships.find((item) => item.home_id === homeId);
        if (membership === undefined || !["holder", "manager"].includes(membership.role)) {
          if (active) setAccessDenied(true);
          return;
        }
        const result = await api.packageCameras(homeId);
        if (!active) return;
        setCameras(result.cameras);
        const first = result.cameras[0];
        if (first !== undefined) selectCamera(first);
      } catch (loadError) {
        if (!active) return;
        if (api.httpStatus(loadError) === 409) setConsentRequired(true);
        else setError(true);
      } finally {
        if (active) setLoading(false);
      }
    }
    void loadCameras();
    return () => { active = false; };
  }, [homeId, selectCamera]);

  const onCropChange = useCallback((nextCrop: NormalizedCrop) => {
    setCrop(nextCrop);
    setDraft(cropDraft(nextCrop));
  }, []);
  const onViewStateChange = useCallback((nextState: ViewState) => {
    setViewState(nextState);
  }, []);

  const camera = cameras.find((candidate) => candidate.deviceId === cameraId) ?? null;
  const validCrop = crop;
  const draftIsEmpty = draft.every((value) => value.trim() === "");
  const draftIsComplete = draft.every((value) => value.trim() !== "");
  const draftCrop = cropFromDraft(draft);
  const draftIsValid = draftIsEmpty ? crop === null : draftIsComplete && draftCrop !== null;
  const changed = camera !== null && (
    packageEnabled !== camera.packageWatchEnabled
    || isSolar !== camera.isSolar
    || !sameCrop(validCrop, camera.packageCropBbox)
  );
  const canSubmit = camera !== null && changed && !saving
    && draftIsValid && (!packageEnabled || validCrop !== null);

  async function openPreview() {
    if (camera === null || !camera.online) return;
    setError(false);
    setTicket(null);
    setViewState("connecting");
    try {
      const preview = await api.packagePreviewTicket(homeId, camera.deviceId);
      setTicket(preview.ticket);
    } catch {
      setViewState("failed");
      setError(true);
    }
  }

  function updateCoordinate(index: number, value: string) {
    const nextDraft = [...draft] as [string, string, string, string];
    nextDraft[index] = value;
    setDraft(nextDraft);
    const parsed = cropFromDraft(nextDraft);
    if (parsed !== null) setCrop(parsed);
  }

  async function submit() {
    if (!canSubmit || camera === null) return;
    const change: CameraVirtualSensorChange = {
      package_watch_enabled: packageEnabled,
      is_solar: isSolar,
      package_crop_bbox: validCrop,
    };
    setSaving(true);
    setError(false);
    try {
      const result = await api.requestCameraVirtualSensorChange(homeId, camera.deviceId, change);
      setConfirmationId(result.confirmation_id);
    } catch {
      setError(true);
    } finally {
      setSaving(false);
    }
  }

  if (loading) return <p role="status" aria-live="polite">{strings.loading}</p>;
  if (accessDenied) return null;
  if (consentRequired) return <article className="card p-6" aria-labelledby="package-watch-setup-title">
    <h2 id="package-watch-setup-title" className="text-xl font-bold">{strings.packageSetupTitle}</h2>
    <p className="mt-3 text-sm text-slate-700" role="status">{strings.packageConsentNeeded}</p>
  </article>;
  return <article className="card p-6" aria-labelledby="package-watch-setup-title">
    <h2 id="package-watch-setup-title" className="text-xl font-bold">{strings.packageSetupTitle}</h2>
    <p className="mt-3 text-sm text-slate-700">{strings.packageSetupDescription}</p>
    {cameras.length === 0
      ? <p className="mt-4 text-slate-600" role="status">{strings.packageNoCameras}</p>
      : <>
        <label className="mt-5 block text-sm font-semibold" htmlFor="package-camera">{strings.packageSelectCamera}</label>
        <select id="package-camera" className="mt-2 w-full rounded-lg border border-slate-300 p-3"
          value={cameraId} onChange={(event) => {
            const selected = cameras.find((candidate) => candidate.deviceId === event.target.value);
            if (selected !== undefined) selectCamera(selected);
          }}>
          {cameras.map((candidate) => <option key={candidate.deviceId} value={candidate.deviceId}>{candidate.name}</option>)}
        </select>
        {camera !== null && <>
          <p className="mt-3 text-sm" role="status">{camera.online ? strings.packageCameraOnline : strings.packageCameraOffline}</p>
          <label className="mt-4 flex items-center gap-3">
            <input type="checkbox" checked={packageEnabled} onChange={(event) => setPackageEnabled(event.target.checked)} />
            <span>{strings.packageMonitoringEnabled}</span>
          </label>
          <label className="mt-3 flex items-center gap-3">
            <input type="checkbox" checked={isSolar} onChange={(event) => setIsSolar(event.target.checked)} />
            <span>{strings.packageSolarPowered}</span>
          </label>
          <button className="button button-secondary mt-5" type="button" disabled={!camera.online || viewState === "connecting"}
            onClick={() => { void openPreview(); }}>{strings.packageOpenPreview}</button>
          {ticket !== null && <LiveCameraView
            ticket={ticket}
            cropSelection={{ bbox: validCrop, onChange: onCropChange }}
            onStateChange={onViewStateChange}
          />}
          <fieldset className="mt-5 grid gap-3 sm:grid-cols-2">
            <legend className="mb-2 font-semibold">{strings.packageCropCoordinates}</legend>
            {([strings.packageCropLeft, strings.packageCropTop, strings.packageCropRight, strings.packageCropBottom] as const).map((label, index) => (
              <label className="block text-sm" key={label}>
                {label}
                <input className="mt-1 block w-full rounded-lg border border-slate-300 p-2" type="number"
                  min={0} max={100} step={1} inputMode="numeric" value={draft[index]}
                  onChange={(event) => updateCoordinate(index, event.target.value)} />
              </label>
            ))}
            <p className="text-sm text-slate-600 sm:col-span-2">{strings.packageCropHelp}</p>
            {packageEnabled && validCrop === null && <p className="text-sm text-danger sm:col-span-2" role="alert">{strings.packageCropRequired}</p>}
          </fieldset>
          <button className="mt-3 text-sm font-semibold underline" type="button"
            onClick={() => { setCrop(null); setDraft(["", "", "", ""]); }}>{strings.packageClearCrop}</button>
          <button className="button button-primary mt-5" type="button" disabled={!canSubmit} onClick={() => { void submit(); }}>
            {saving ? strings.loading : strings.packageRequestApproval}
          </button>
        </>}
      </>}
    {confirmationId !== null && <p className="mt-4 rounded-lg bg-accentSoft p-4 font-semibold" role="status" aria-live="polite">
      {strings.packageApprovalPending} <a className="underline" href={`/confirm/${confirmationId}`}>{strings.packageReviewRequest}</a>
    </p>}
    {error && <p className="mt-4 text-danger" role="alert">{strings.packageSetupError}</p>}
    {ticket !== null && viewState === "failed" && <p className="mt-3 text-warning" role="status">{strings.packagePreviewUnavailable}</p>}
  </article>;
}
