"use client";

import { useCallback, useEffect, useState } from "react";
import { api, type DashboardCamera, type HomeStatus } from "@/lib/api";
import { VirtualSensorConsent } from "@/components/VirtualSensorConsent";
import { PackageWatchSetup } from "@/components/PackageWatchSetup";
import { LiveCameraView } from "@/components/LiveCameraView";
import { strings } from "@/strings";

/* eslint-disable @next/next/no-img-element -- Ring snapshots use short-lived signed URLs. */
export function HomeView() {
  const [status, setStatus] = useState<HomeStatus | null>(null);
  const [cameras, setCameras] = useState<DashboardCamera[]>([]);
  const [selectedCameraId, setSelectedCameraId] = useState<string | null>(null);
  const [liveTicket, setLiveTicket] = useState<string | null>(null);
  const [liveStarting, setLiveStarting] = useState(false);
  const [liveIssue, setLiveIssue] = useState<"offline" | "unavailable" | null>(null);
  const [cameraFailed, setCameraFailed] = useState(false);
  const [snapshotRefreshFailed, setSnapshotRefreshFailed] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [failed, setFailed] = useState(false);
  const selectedCamera = cameras.find((camera) => camera.deviceId === selectedCameraId) ?? null;
  const markCameraOffline = useCallback((deviceId: string) => {
    setCameras((current) => current.map((camera) => camera.deviceId === deviceId
      ? { ...camera, status: "offline", online: false }
      : camera));
  }, []);
  const markSelectedCameraOffline = useCallback(() => {
    if (selectedCameraId !== null) markCameraOffline(selectedCameraId);
  }, [markCameraOffline, selectedCameraId]);
  useEffect(() => {
    let active = true;
    void api.homeStatus().then((value) => { if (active) setStatus(value); }).catch(() => { if (active) setFailed(true); });
    return () => { active = false; };
  }, []);
  const refreshCameras = useCallback(async (homeId: string) => {
    setRefreshing(true);
    try {
      const result = await api.cameraDashboard(homeId);
      setCameras(result.cameras);
      setCameraFailed(false);
    } catch {
      setCameraFailed(true);
    } finally {
      setRefreshing(false);
    }
  }, []);
  useEffect(() => {
    if (status !== null) void refreshCameras(status.homeId);
  }, [refreshCameras, status]);
  if (failed) return <p className="mt-8 rounded-xl bg-white p-5 text-warning" role="status">{strings.loadError}</p>;
  if (status === null) return <p className="mt-8 text-slate-600" role="status" aria-live="polite">{strings.loading}</p>;
  const ringLabel = status.ring.status === "active" ? strings.ringActive
    : status.ring.status === "pending" ? strings.ringPending
      : status.ring.status === "broken" ? strings.ringBroken : strings.ringUnlinked;
  const packageLabel = status.packageWaiting.status === "waiting" ? strings.packageWaiting
    : status.packageWaiting.status === "cant_confirm" ? strings.packageCantConfirm
      : status.packageWaiting.status === "consent_required" ? strings.packageConsentRequired
        : status.packageWaiting.status === "setup_required" ? strings.packageSetupRequired
          : status.packageWaiting.status === "checking" ? strings.packageChecking
            : status.packageWaiting.status === "clear" ? strings.packageClear : strings.packageDisabled;
  const statusLabel = (camera: DashboardCamera): string => camera.status === "offline"
    ? strings.cameraOffline
    : camera.status === "needs_attention" ? strings.cameraNeedsAttention : strings.cameraOnline;
  async function startLive(camera: DashboardCamera): Promise<void> {
    if (status === null) {
      setLiveIssue("unavailable");
      return;
    }
    setLiveIssue(null);
    setLiveTicket(null);
    setLiveStarting(true);
    try {
      const result = await api.cameraLiveTicket(status.homeId, camera.deviceId);
      setLiveTicket(result.ticket);
    } catch (error) {
      if (api.httpStatus(error) === 503) {
        markCameraOffline(camera.deviceId);
        setLiveIssue("offline");
      } else {
        setLiveIssue("unavailable");
      }
    } finally {
      setLiveStarting(false);
    }
  }
  async function refreshSnapshot(camera: DashboardCamera): Promise<void> {
    if (status === null) {
      setSnapshotRefreshFailed(true);
      return;
    }
    setSnapshotRefreshFailed(false);
    try {
      const updated = await api.refreshCameraSnapshot(status.homeId, camera.deviceId);
      setCameras((current) => current.map((item) => item.deviceId === updated.deviceId ? updated : item));
    } catch (error) {
      if (api.httpStatus(error) === 503) markCameraOffline(camera.deviceId);
      else setSnapshotRefreshFailed(true);
    }
  }
  return <section aria-label={strings.homeStatus} className="mt-8 grid gap-4 sm:grid-cols-2">
    <article className="card p-6 sm:col-span-2" aria-labelledby="camera-dashboard-title">
      <div className="flex items-center justify-between gap-3">
        <h2 id="camera-dashboard-title" className="text-xl font-bold">{strings.cameraDashboard}</h2>
        <button className="button button-secondary" type="button" disabled={refreshing}
          onClick={() => { void refreshCameras(status.homeId); }}>
          {refreshing ? strings.loading : strings.refresh}
        </button>
      </div>
      {cameraFailed && <p className="mt-4 text-warning" role="status">{strings.cameraDashboardError}</p>}
      {!cameraFailed && cameras.length === 0 && <p className="mt-4 text-slate-600">{strings.noCoveredCameras}</p>}
      {cameras.length > 0 && <div className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {cameras.map((camera) => <button key={camera.deviceId} type="button"
          className={`card overflow-hidden text-left ${selectedCameraId === camera.deviceId ? "ring-2 ring-accent" : ""}`}
          aria-pressed={selectedCameraId === camera.deviceId}
          onClick={() => { setSelectedCameraId(camera.deviceId); setLiveTicket(null); setLiveIssue(null); setLiveStarting(false); void refreshSnapshot(camera); }}>
          {camera.snapshotUrl !== null
            ? <img className="aspect-video w-full object-cover" src={camera.snapshotUrl} alt={`${camera.name} snapshot`} />
            : <div className="flex aspect-video items-center justify-center bg-slate-100 px-4 text-center text-sm text-slate-600">{strings.cameraSnapshotUnavailable}</div>}
          <span className="block px-4 pt-3 text-base font-semibold">{camera.name}</span>
          <span className="m-4 mt-2 inline-flex rounded-full bg-accentSoft px-3 py-1 text-sm font-semibold" role="status">{statusLabel(camera)}</span>
        </button>)}
      </div>}
      {selectedCamera !== null && <section className="mt-6 rounded-xl border border-slate-200 p-4" aria-label={`${selectedCamera.name} details`}>
        <h3 className="text-lg font-bold">{selectedCamera.name}</h3>
        <p className="mt-2" role="status">{statusLabel(selectedCamera)}</p>
        {selectedCamera.snapshotUrl !== null && <img className="mt-3 aspect-video w-full rounded-xl object-contain"
          src={selectedCamera.snapshotUrl} alt={`${selectedCamera.name} latest snapshot`} />}
        {selectedCamera.snapshotUrl !== null && selectedCamera.snapshotCapturedAt !== null
          && <p className="mt-2 text-sm text-slate-600">{strings.cameraSnapshotTaken(new Intl.DateTimeFormat(undefined, {
            dateStyle: "medium", timeStyle: "short", timeZone: status.timezone,
          }).format(new Date(selectedCamera.snapshotCapturedAt)))}</p>}
        {selectedCamera.snapshotUrl !== null && selectedCamera.snapshotCapturedAt === null
          && <p className="mt-2 text-sm text-slate-600">{strings.cameraSnapshotTimeUnavailable}</p>}
        <p className="mt-2 text-sm text-slate-600">{strings.cameraHistoryNotice}</p>
        {snapshotRefreshFailed && <p className="mt-2 text-warning" role="status">{strings.cameraSnapshotRefreshError}</p>}
        <button className="button button-secondary mt-3" type="button" onClick={() => { void refreshSnapshot(selectedCamera); }}>
          {strings.cameraRefreshSnapshot}
        </button>
        {liveTicket === null
          ? <button className="button button-primary mt-4" type="button" disabled={!selectedCamera.online || liveStarting}
              onClick={() => { void startLive(selectedCamera); }}>{liveStarting ? strings.liveConnecting : strings.cameraLive}</button>
          : <LiveCameraView key={selectedCamera.deviceId} ticket={liveTicket}
              onOffline={markSelectedCameraOffline} />}
        {liveIssue !== null && <p className="mt-3 text-warning" role="status">{liveIssue === "offline"
          ? strings.liveOffline : strings.cameraLiveStartError}</p>}
      </section>}
    </article>
    <article className="card p-6"><h2 className="text-xl font-bold">{strings.linkStatus}</h2>
      <p className="mt-4 rounded-lg bg-accentSoft px-4 py-3 font-semibold" role="status">{ringLabel}</p>
      <a className="button button-primary mt-5" href="/link">{strings.connectRing}</a>
    </article>
    <article className="card p-6" aria-labelledby="package-waiting-title">
      <h2 id="package-waiting-title" className="text-xl font-bold">{strings.packageWaitingTitle}</h2>
      <p className="mt-4 rounded-lg bg-accentSoft px-4 py-3 font-semibold" role="status" aria-live="polite">{packageLabel}</p>
    </article>
    <VirtualSensorConsent homeId={status.homeId} />
    <PackageWatchSetup homeId={status.homeId} />
  </section>;
}
