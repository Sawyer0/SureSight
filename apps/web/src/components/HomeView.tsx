"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { api, type DashboardCamera, type HomeStatus } from "@/lib/api";
import { VirtualSensorConsent } from "@/components/VirtualSensorConsent";
import { CameraConsent } from "@/components/CameraConsent";
import { PackageWaitingClear } from "@/components/PackageWaitingClear";
import { LiveCameraView } from "@/components/LiveCameraView";
import { ChangeAssistant } from "@/components/ChangeAssistant";
import { strings } from "@/strings";

/* eslint-disable @next/next/no-img-element -- Ring snapshots use short-lived signed URLs. */
const PULL_TO_REFRESH_DISTANCE = 64;
const CAMERA_STATUS_REFRESH_INTERVAL_MS = 60_000;

export function HomeView() {
  const [status, setStatus] = useState<HomeStatus | null>(null);
  const [cameras, setCameras] = useState<DashboardCamera[]>([]);
  const [selectedCameraId, setSelectedCameraId] = useState<string | null>(null);
  const [liveTicket, setLiveTicket] = useState<string | null>(null);
  const [liveStarting, setLiveStarting] = useState(false);
  const [liveIssue, setLiveIssue] = useState<"offline" | "unavailable" | null>(null);
  const [cameraFailed, setCameraFailed] = useState(false);
  const [snapshotRefreshFailed, setSnapshotRefreshFailed] = useState(false);
  const [acceptViewFailed, setAcceptViewFailed] = useState(false);
  const [acceptedViewPreview, setAcceptedViewPreview] = useState<{ url: string; capturedAt: string } | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshAnnouncement, setRefreshAnnouncement] = useState("");
  const [failed, setFailed] = useState(false);
  const [homeName, setHomeName] = useState("");
  const [homeNameBusy, setHomeNameBusy] = useState(false);
  const [homeNameSaved, setHomeNameSaved] = useState(false);
  const [homeNameFailed, setHomeNameFailed] = useState(false);
  const camerasRef = useRef<DashboardCamera[]>([]);
  const touchStartY = useRef<number | null>(null);
  const isRefreshing = useRef(false);
  const latestStatus = useRef<HomeStatus | null>(status);
  latestStatus.current = status;
  const selectedCamera = cameras.find((camera) => camera.deviceId === selectedCameraId) ?? null;
  const markCameraOffline = useCallback((deviceId: string) => {
    const updated = camerasRef.current.map((camera) => camera.deviceId === deviceId
      ? { ...camera, status: "offline" as const, online: false }
      : camera);
    camerasRef.current = updated;
    setCameras(updated);
  }, []);
  const markSelectedCameraOffline = useCallback(() => {
    if (selectedCameraId !== null) markCameraOffline(selectedCameraId);
  }, [markCameraOffline, selectedCameraId]);
  useEffect(() => {
    let active = true;
    void api.homeStatus().then((value) => {
      if (active) {
        setStatus(value);
        setHomeName(value.name);
      }
    }).catch(() => { if (active) setFailed(true); });
    return () => { active = false; };
  }, []);
  useEffect(() => () => {
    if (acceptedViewPreview !== null) URL.revokeObjectURL(acceptedViewPreview.url);
  }, [acceptedViewPreview]);
  const refreshCameras = useCallback(async (homeId: string) => {
    if (isRefreshing.current) return;
    isRefreshing.current = true;
    setRefreshing(true);
    setRefreshAnnouncement(strings.loading);
    try {
      const result = await api.cameraDashboard(homeId);
      const previousById = new Map(camerasRef.current.map((camera) => [camera.deviceId, camera]));
      const cameraChanged = (camera: DashboardCamera): boolean => {
        const previous = previousById.get(camera.deviceId);
        return previous !== undefined
          && (previous.status !== camera.status || previous.viewChanged !== camera.viewChanged);
      };
      const affectedCameras = result.cameras.filter((camera) => camera.online && cameraChanged(camera));
      const dashboardCameras = result.cameras.map((camera) => {
        const previous = previousById.get(camera.deviceId);
        return previous !== undefined && !cameraChanged(camera)
          ? { ...camera, snapshotUrl: previous.snapshotUrl, snapshotCapturedAt: previous.snapshotCapturedAt }
          : camera;
      });
      camerasRef.current = dashboardCameras;
      setCameras(dashboardCameras);
      setCameraFailed(false);
      setRefreshAnnouncement("Camera status refreshed.");
      if (affectedCameras.length > 0) {
        const snapshots = await Promise.all(affectedCameras.map(async (camera) => {
          try {
            return await api.refreshCameraSnapshot(homeId, camera.deviceId);
          } catch (error) {
            if (api.httpStatus(error) === 503) {
              return { ...camera, status: "offline" as const, online: false };
            }
            return null;
          }
        }));
        const updated = snapshots.filter((camera): camera is DashboardCamera => camera !== null);
        if (updated.length > 0) {
          const byId = new Map(updated.map((camera) => [camera.deviceId, camera]));
          camerasRef.current = camerasRef.current.map((camera) => byId.get(camera.deviceId) ?? camera);
          setCameras(camerasRef.current);
        }
      }
    } catch {
      setCameraFailed(true);
      setRefreshAnnouncement(strings.cameraDashboardError);
    } finally {
      isRefreshing.current = false;
      setRefreshing(false);
    }
  }, []);
  useEffect(() => {
    if (status === null) return;
    void refreshCameras(status.homeId);
    const interval = window.setInterval(() => {
      if (document.visibilityState === "visible") void refreshCameras(status.homeId);
    }, CAMERA_STATUS_REFRESH_INTERVAL_MS);
    return () => window.clearInterval(interval);
  }, [refreshCameras, status]);
  if (failed) return <p className="mt-8 rounded-xl bg-white p-5 text-warning" role="status">{strings.loadError}</p>;
  if (status === null) return <p className="mt-8 text-slate-600" role="status" aria-live="polite">{strings.loading}</p>;
  const ringLabel = status.ring.status === "active" ? strings.ringActive
    : status.ring.status === "pending" ? strings.ringPending
      : status.ring.status === "broken" ? strings.ringBroken : strings.ringUnlinked;
  const packageLabel = status.packageWaiting.status === "waiting" ? strings.packageWaiting
    : status.packageWaiting.status === "cant_confirm" ? strings.packageCantConfirm
      : status.packageWaiting.status === "consent_required" ? strings.packageConsentRequired
        : status.packageWaiting.status === "checking" ? strings.packageChecking
          : status.packageWaiting.status === "clear" ? strings.packageClear : strings.packageDisabled;
  const statusLabel = (camera: DashboardCamera): string => camera.status === "offline"
    ? strings.cameraOffline
    : camera.status === "needs_light" ? strings.cameraNeedsLight
      : camera.viewChanged ? strings.cameraViewChanged
      : camera.status === "needs_attention" ? strings.cameraNeedsAttention : strings.cameraOnline;
  async function startLive(camera: DashboardCamera): Promise<void> {
    const homeId = latestStatus.current?.homeId;
    if (homeId === undefined) {
      setLiveIssue("unavailable");
      return;
    }
    setLiveIssue(null);
    setLiveTicket(null);
    setLiveStarting(true);
    try {
      const result = await api.cameraLiveTicket(homeId, camera.deviceId);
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
    const homeId = latestStatus.current?.homeId;
    if (homeId === undefined) {
      setSnapshotRefreshFailed(true);
      return;
    }
    setSnapshotRefreshFailed(false);
    try {
      const updated = await api.refreshCameraSnapshot(homeId, camera.deviceId);
      const current = camerasRef.current.map((item) => item.deviceId === updated.deviceId ? updated : item);
      camerasRef.current = current;
      setCameras(current);
    } catch (error) {
      if (api.httpStatus(error) === 503) markCameraOffline(camera.deviceId);
      else setSnapshotRefreshFailed(true);
    }
  }
  async function acceptChangedView(camera: DashboardCamera): Promise<void> {
    const homeId = latestStatus.current?.homeId;
    if (homeId === undefined) {
      setAcceptViewFailed(true);
      return;
    }
    setAcceptViewFailed(false);
    try {
      const result = await api.acceptCameraView(homeId, camera.deviceId);
      setAcceptedViewPreview({ url: URL.createObjectURL(result.frame), capturedAt: result.capturedAt });
      const updated = camerasRef.current.map((item) => item.deviceId === camera.deviceId
        ? { ...item, status: "online" as const, online: true, viewChanged: false }
        : item);
      camerasRef.current = updated;
      setCameras(updated);
      setRefreshAnnouncement(strings.cameraNewViewAccepted);
    } catch {
      setAcceptViewFailed(true);
    }
  }
  async function saveHomeName(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    if (homeNameBusy || homeName.trim().length === 0 || homeName.trim().length > 80) return;
    const homeId = latestStatus.current?.homeId;
    if (homeId === undefined) return;
    setHomeNameBusy(true);
    setHomeNameSaved(false);
    setHomeNameFailed(false);
    try {
      const updated = await api.updateHomeName(homeId, homeName.trim());
      setHomeName(updated.name);
      setStatus((current) => current === null ? current : { ...current, name: updated.name });
      setHomeNameSaved(true);
    } catch {
      setHomeNameFailed(true);
    } finally {
      setHomeNameBusy(false);
    }
  }
  return <section aria-label={strings.homeStatus} className="mt-8 grid gap-4 sm:grid-cols-2">
    <article className="card p-6 sm:col-span-2" aria-labelledby="home-name-title">
      <h2 id="home-name-title" className="text-xl font-bold">{strings.homeNameTitle}</h2>
      <form className="mt-4 flex flex-wrap items-end gap-3" onSubmit={(event) => { void saveHomeName(event); }}>
        <label className="grid min-w-48 flex-1 gap-2 text-sm font-semibold">
          {strings.homeNameLabel}
          <input className="min-h-12 rounded-lg border border-line px-3 font-normal" maxLength={80} required value={homeName} onChange={(event) => {
            setHomeName(event.target.value);
            setHomeNameSaved(false);
            setHomeNameFailed(false);
          }} />
        </label>
        <button className="button button-secondary" type="submit" disabled={homeNameBusy || homeName.trim().length === 0}>
          {homeNameBusy ? strings.homeNameSaving : strings.homeNameSave}
        </button>
      </form>
      {homeNameSaved && <p className="mt-3 text-sm" role="status">{strings.homeNameSaved}</p>}
      {homeNameFailed && <p className="mt-3 text-sm text-warning" role="alert">{strings.homeNameError}</p>}
    </article>
    <article className="card p-6 sm:col-span-2" aria-labelledby="camera-dashboard-title"
      onTouchStart={(event) => {
        touchStartY.current = window.scrollY <= 0 ? event.touches[0]?.clientY ?? null : null;
      }}
      onTouchEnd={(event) => {
        const startY = touchStartY.current;
        touchStartY.current = null;
        const endY = event.changedTouches[0]?.clientY;
        if (startY !== null && endY !== undefined && endY - startY >= PULL_TO_REFRESH_DISTANCE
          && latestStatus.current !== null && !refreshing) {
          void refreshCameras(latestStatus.current.homeId);
        }
      }}>
      <div className="flex items-center justify-between gap-3">
        <h2 id="camera-dashboard-title" className="text-xl font-bold">{strings.cameraDashboard}</h2>
        <button className="button button-secondary" type="button" disabled={refreshing}
          onClick={() => { void refreshCameras(status.homeId); }}>
          {refreshing ? strings.loading : strings.refresh}
        </button>
      </div>
      <p className="sr-only" role="status" aria-live="polite">{refreshAnnouncement}</p>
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
        {selectedCamera.viewChanged && <button className="button button-secondary mt-3" type="button"
          disabled={!selectedCamera.online} onClick={() => { void acceptChangedView(selectedCamera); }}>
          {strings.cameraAcceptNewView}
        </button>}
        {acceptViewFailed && <p className="mt-2 text-warning" role="status">{strings.cameraAcceptNewViewError}</p>}
        {acceptedViewPreview !== null && <figure className="mt-3">
          <img className="aspect-video w-full rounded-xl object-contain" src={acceptedViewPreview.url}
            alt={`${selectedCamera.name} confirmed new view`} />
          <figcaption className="mt-2 text-sm text-slate-600">{strings.cameraSnapshotTaken(new Intl.DateTimeFormat(undefined, {
            dateStyle: "medium", timeStyle: "short", timeZone: status.timezone,
          }).format(new Date(acceptedViewPreview.capturedAt)))}</figcaption>
        </figure>}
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
      {status.packageWaiting.status === "waiting" && <PackageWaitingClear
        homeId={status.homeId}
        onCleared={() => setStatus((current) => current === null ? current : {
          ...current,
          packageWaiting: { ...current.packageWaiting, status: "clear" },
        })}
      />}
    </article>
    <CameraConsent homeId={status.homeId} />
    <VirtualSensorConsent homeId={status.homeId} />
    <ChangeAssistant homeId={status.homeId} />
  </section>;
}
