"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { api, type DashboardCamera, type HomeStatus } from "@/lib/api";
import { strings } from "@/strings";

const CAMERA_STATUS_REFRESH_INTERVAL_MS = 60_000;

export type LiveIssue = "offline" | "unavailable" | null;
export type AcceptedViewPreview = Readonly<{ url: string; capturedAt: string }>;

export function useHomeData() {
  const [status, setStatus] = useState<HomeStatus | null>(null);
  const [cameras, setCameras] = useState<DashboardCamera[]>([]);
  const [selectedCameraId, setSelectedCameraId] = useState<string | null>(null);
  const [liveTicket, setLiveTicket] = useState<string | null>(null);
  const [liveStarting, setLiveStarting] = useState(false);
  const [liveIssue, setLiveIssue] = useState<LiveIssue>(null);
  const [cameraFailed, setCameraFailed] = useState(false);
  const [snapshotRefreshFailed, setSnapshotRefreshFailed] = useState(false);
  const [acceptViewFailed, setAcceptViewFailed] = useState(false);
  const [acceptedViewPreview, setAcceptedViewPreview] = useState<AcceptedViewPreview | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshAnnouncement, setRefreshAnnouncement] = useState("");
  const [failed, setFailed] = useState(false);
  const [authRequired, setAuthRequired] = useState(false);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [homeName, setHomeName] = useState("");
  const [homeNameBusy, setHomeNameBusy] = useState(false);
  const [homeNameSaved, setHomeNameSaved] = useState(false);
  const [homeNameFailed, setHomeNameFailed] = useState(false);

  const camerasRef = useRef<DashboardCamera[]>([]);
  const isRefreshing = useRef(false);
  const mountedRef = useRef(true);
  const selectedCameraIdRef = useRef<string | null>(null);
  const liveRequestSeqRef = useRef(0);
  const latestStatus = useRef<HomeStatus | null>(status);
  latestStatus.current = status;
  const homeId = status?.homeId;

  const selectedCamera = cameras.find((camera) => camera.deviceId === selectedCameraId) ?? null;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const markCameraOffline = useCallback((deviceId: string) => {
    const updated = camerasRef.current.map((camera) =>
      camera.deviceId === deviceId ? { ...camera, status: "offline" as const, online: false } : camera,
    );
    camerasRef.current = updated;
    setCameras(updated);
  }, []);

  const markSelectedCameraOffline = useCallback(() => {
    if (selectedCameraId !== null) markCameraOffline(selectedCameraId);
  }, [markCameraOffline, selectedCameraId]);

  useEffect(() => {
    let active = true;
    void api.homeStatus()
      .then((value) => {
        if (active) {
          setStatus(value);
          setHomeName(value.name);
        }
      })
      .catch((loadError: unknown) => {
        if (!active) return;
        if (api.httpStatus(loadError) === 401) {
          setAuthRequired(true);
          return;
        }
        setFailed(true);
      });
    return () => {
      active = false;
    };
  }, [loadAttempt]);

  const retryHomeLoad = useCallback(() => {
    setFailed(false);
    setAuthRequired(false);
    setLoadAttempt((attempt) => attempt + 1);
  }, []);

  useEffect(
    () => () => {
      if (acceptedViewPreview !== null) URL.revokeObjectURL(acceptedViewPreview.url);
    },
    [acceptedViewPreview],
  );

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
        return (
          previous !== undefined &&
          (previous.status !== camera.status || previous.viewChanged !== camera.viewChanged)
        );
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
      setRefreshAnnouncement(strings.cameraStatusRefreshed);
      if (affectedCameras.length > 0) {
        const snapshots = await Promise.all(
          affectedCameras.map(async (camera) => {
            try {
              return await api.refreshCameraSnapshot(homeId, camera.deviceId);
            } catch (error) {
              if (api.httpStatus(error) === 503) {
                return { ...camera, status: "offline" as const, online: false };
              }
              return null;
            }
          }),
        );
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
    if (homeId === undefined) return;
    void refreshCameras(homeId);
    const interval = window.setInterval(() => {
      if (document.visibilityState === "visible") void refreshCameras(homeId);
    }, CAMERA_STATUS_REFRESH_INTERVAL_MS);
    return () => window.clearInterval(interval);
  }, [refreshCameras, homeId]);

  const startLive = useCallback(
    async (camera: DashboardCamera): Promise<void> => {
      const currentHomeId = latestStatus.current?.homeId;
      if (currentHomeId === undefined) {
        setLiveIssue("unavailable");
        return;
      }
      const requestSeq = liveRequestSeqRef.current + 1;
      liveRequestSeqRef.current = requestSeq;
      setLiveIssue(null);
      setLiveTicket(null);
      setLiveStarting(true);
      try {
        const result = await api.cameraLiveTicket(currentHomeId, camera.deviceId);
        if (
          !mountedRef.current ||
          liveRequestSeqRef.current !== requestSeq ||
          selectedCameraIdRef.current !== camera.deviceId
        ) {
          return;
        }
        setLiveTicket(result.ticket);
      } catch (error) {
        if (api.httpStatus(error) === 503) {
          markCameraOffline(camera.deviceId);
          if (
            mountedRef.current &&
            liveRequestSeqRef.current === requestSeq &&
            selectedCameraIdRef.current === camera.deviceId
          ) {
            setLiveIssue("offline");
          }
        } else if (
          mountedRef.current &&
          liveRequestSeqRef.current === requestSeq &&
          selectedCameraIdRef.current === camera.deviceId
        ) {
          setLiveIssue("unavailable");
        }
      } finally {
        if (mountedRef.current && liveRequestSeqRef.current === requestSeq) {
          setLiveStarting(false);
        }
      }
    },
    [markCameraOffline],
  );

  const refreshSnapshot = useCallback(
    async (camera: DashboardCamera): Promise<void> => {
      const currentHomeId = latestStatus.current?.homeId;
      if (currentHomeId === undefined) {
        setSnapshotRefreshFailed(true);
        return;
      }
      setSnapshotRefreshFailed(false);
      try {
        const updated = await api.refreshCameraSnapshot(currentHomeId, camera.deviceId);
        if (!mountedRef.current) return;
        const current = camerasRef.current.map((item) => (item.deviceId === updated.deviceId ? updated : item));
        camerasRef.current = current;
        setCameras(current);
      } catch (error) {
        if (!mountedRef.current) return;
        if (api.httpStatus(error) === 503) markCameraOffline(camera.deviceId);
        else if (selectedCameraIdRef.current === camera.deviceId) setSnapshotRefreshFailed(true);
      }
    },
    [markCameraOffline],
  );

  const acceptChangedView = useCallback(async (camera: DashboardCamera): Promise<void> => {
    const currentHomeId = latestStatus.current?.homeId;
    if (currentHomeId === undefined) {
      setAcceptViewFailed(true);
      return;
    }
    setAcceptViewFailed(false);
    try {
      const result = await api.acceptCameraView(currentHomeId, camera.deviceId);
      if (!mountedRef.current) return;
      if (selectedCameraIdRef.current === camera.deviceId) {
        setAcceptedViewPreview({ url: URL.createObjectURL(result.frame), capturedAt: result.capturedAt });
      }
      const updated = camerasRef.current.map((item) =>
        item.deviceId === camera.deviceId
          ? { ...item, status: "online" as const, online: true, viewChanged: false }
          : item,
      );
      camerasRef.current = updated;
      setCameras(updated);
      setRefreshAnnouncement(strings.cameraNewViewAccepted);
    } catch {
      if (mountedRef.current && selectedCameraIdRef.current === camera.deviceId) {
        setAcceptViewFailed(true);
      }
    }
  }, []);

  const selectCamera = useCallback(
    (camera: DashboardCamera) => {
      selectedCameraIdRef.current = camera.deviceId;
      liveRequestSeqRef.current += 1;
      setSelectedCameraId(camera.deviceId);
      setAcceptedViewPreview(null);
      setAcceptViewFailed(false);
      setSnapshotRefreshFailed(false);
      setLiveTicket(null);
      setLiveIssue(null);
      setLiveStarting(false);
      void refreshSnapshot(camera);
    },
    [refreshSnapshot],
  );

  const saveHomeName = useCallback(
    async (event: FormEvent<HTMLFormElement>): Promise<void> => {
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
        setStatus((current) => (current === null ? current : { ...current, name: updated.name }));
        setHomeNameSaved(true);
      } catch {
        setHomeNameFailed(true);
      } finally {
        setHomeNameBusy(false);
      }
    },
    [homeName, homeNameBusy],
  );

  const clearPackageStatus = useCallback(() => {
    setStatus((current) =>
      current === null
        ? current
        : { ...current, packageWaiting: { ...current.packageWaiting, status: "clear" } },
    );
  }, []);

  const updateHomeNameInput = useCallback((value: string) => {
    setHomeName(value);
    setHomeNameSaved(false);
    setHomeNameFailed(false);
  }, []);

  return {
    status,
    cameras,
    selectedCamera,
    selectedCameraId,
    liveTicket,
    liveStarting,
    liveIssue,
    cameraFailed,
    snapshotRefreshFailed,
    acceptViewFailed,
    acceptedViewPreview,
    refreshing,
    refreshAnnouncement,
    failed,
    authRequired,
    homeName,
    homeNameBusy,
    homeNameSaved,
    homeNameFailed,
    latestStatus,
    retryHomeLoad,
    refreshCameras,
    startLive,
    refreshSnapshot,
    acceptChangedView,
    selectCamera,
    markSelectedCameraOffline,
    saveHomeName,
    clearPackageStatus,
    updateHomeNameInput,
  };
}
