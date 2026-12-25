"use client";

import { useEffect, useRef } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useHomeData } from "@/hooks/useHomeData";
import { VirtualSensorConsent } from "@/components/VirtualSensorConsent";
import { CameraConsent } from "@/components/CameraConsent";
import { PackageWaitingClear } from "@/components/PackageWaitingClear";
import { LiveCameraView } from "@/components/LiveCameraView";
import { ChangeAssistant } from "@/components/ChangeAssistant";
import { Card } from "@/components/ui/Card";
import { Button, buttonClasses } from "@/components/ui/Button";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { Icon } from "@/components/ui/Icon";
import { Mascot } from "@/components/ui/Mascot";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState } from "@/components/ui/EmptyState";
import { InlineAlert } from "@/components/ui/InlineAlert";
import {
  getCameraStatusPresentation,
  getPackageStatusPresentation,
  getRingStatusPresentation,
} from "@/shared/status";
import { formatInHomeTimezone } from "@/shared/format";
import { strings } from "@/strings";

/* eslint-disable @next/next/no-img-element -- Ring snapshots use short-lived signed URLs. */
const PULL_TO_REFRESH_DISTANCE = 64;

export function HomeView() {
  const router = useRouter();
  const data = useHomeData();
  const touchStartY = useRef<number | null>(null);

  useEffect(() => {
    if (data.authRequired) {
      router.replace("/login");
    }
  }, [data.authRequired, router]);

  if (data.failed) {
    return (
      <div className="mt-6">
        <EmptyState
          action={
            <Button onClick={data.retryHomeLoad} type="button" variant="primary">
              {strings.retry}
            </Button>
          }
          description={strings.loadError}
          pose="lost"
          title={strings.loadErrorTitle}
        />
      </div>
    );
  }

  if (data.authRequired || data.status === null) {
    return (
      <div aria-live="polite" className="mt-6 grid gap-4" role="status">
        <span className="sr-only">{strings.loading}</span>
        <Card className="p-6">
          <div className="flex items-center gap-4">
            <Skeleton className="h-20 w-20 shrink-0 rounded-card" />
            <div className="grid flex-1 gap-2.5">
              <Skeleton className="h-6 w-48" />
              <Skeleton className="h-4 w-64 max-w-full" />
            </div>
          </div>
        </Card>
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          <Card className="overflow-hidden">
            <Skeleton className="aspect-video w-full rounded-none" />
            <div className="grid gap-2 p-4">
              <Skeleton className="h-5 w-32" />
              <Skeleton className="h-6 w-20 rounded-pill" />
            </div>
          </Card>
          <Card className="hidden overflow-hidden sm:block">
            <Skeleton className="aspect-video w-full rounded-none" />
            <div className="grid gap-2 p-4">
              <Skeleton className="h-5 w-32" />
              <Skeleton className="h-6 w-20 rounded-pill" />
            </div>
          </Card>
        </div>
      </div>
    );
  }

  const { status, cameras, selectedCamera } = data;
  const ringMeta = getRingStatusPresentation(status.ring.status);
  const packageMeta = getPackageStatusPresentation(status.packageWaiting.status);
  const onlineCount = cameras.filter((camera) => camera.online).length;
  const hasAttention = cameras.some(
    (camera) => !camera.online || camera.status !== "online" || camera.viewChanged,
  );
  const heroPose =
    status.packageWaiting.status === "waiting"
      ? "package"
      : cameras.some((c) => c.status === "needs_light")
        ? "lantern"
        : hasAttention
          ? "inspect"
          : status.ring.status !== "active"
            ? "wave"
            : "clear";

  return (
    <section aria-label={strings.homeStatus} className="mt-6 grid gap-5">
      {/* Hero home summary */}
      <Card className="p-5 sm:p-6">
        <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-center gap-4">
            <div className="shrink-0 rounded-card bg-surfaceSubtle p-2">
              <Mascot decorative pose={heroPose} size={80} />
            </div>
            <div className="min-w-0">
              <p className="text-sm font-semibold text-inkMuted">{status.name}</p>
              <div className="mt-1.5 flex flex-wrap items-center gap-2">
                <StatusBadge
                  icon={ringMeta.tone === "ok" ? "check" : ringMeta.tone === "danger" ? "alert" : "link"}
                  label={strings[ringMeta.labelKey]}
                  tone={ringMeta.tone}
                />
                <span className="tabular-nums text-sm font-medium text-inkMuted">
                  {cameras.length > 0
                    ? strings.camerasOnlineSummary(onlineCount, cameras.length)
                    : strings.camerasNoneSummary}
                </span>
              </div>
              <p className="mt-1.5 text-xs text-inkMuted">
                {strings.timezone}: {status.timezone}
              </p>
            </div>
          </div>
          <Link
            className={buttonClasses(
              status.ring.status === "active" ? "secondary" : "primary",
              "w-full sm:w-auto",
            )}
            href="/link"
          >
            <Icon name="link" size={18} />
            <span>{strings.connectRing}</span>
          </Link>
        </div>
      </Card>

      {/* Package Waiting spotlight */}
      <Card
        aria-labelledby="package-waiting-title"
        as="article"
        className={`p-5 sm:p-6 ${
          status.packageWaiting.status === "waiting"
            ? "border-statusWarn/40 bg-statusWarnSoft"
            : ""
        }`}
      >
        <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-start gap-3.5">
            <span
              aria-hidden="true"
              className={`mt-0.5 inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-control ${
                status.packageWaiting.status === "waiting"
                  ? "bg-surface text-statusWarn"
                  : status.packageWaiting.status === "clear"
                    ? "bg-statusOkSoft text-statusOk"
                    : "bg-surfaceSubtle text-inkMuted"
              }`}
            >
              <Icon name="package" size={22} />
            </span>
            <div className="min-w-0">
              <h2 className="text-lg font-bold text-ink" id="package-waiting-title">
                {strings.packageWaitingTitle}
              </h2>
              <p
                aria-live="polite"
                className="mt-1 text-sm font-medium text-inkMuted"
                role="status"
              >
                {strings[packageMeta.labelKey]}
              </p>
            </div>
          </div>
          {status.packageWaiting.status === "waiting" && (
            <div className="shrink-0">
              <PackageWaitingClear
                homeId={status.homeId}
                onCleared={data.clearPackageStatus}
              />
            </div>
          )}
        </div>
      </Card>

      {/* Camera grid & detail */}
      <Card
        aria-labelledby="camera-dashboard-title"
        as="article"
        className="p-5 sm:p-6"
        onTouchEnd={(event) => {
          const startY = touchStartY.current;
          touchStartY.current = null;
          const endY = event.changedTouches[0]?.clientY;
          if (
            startY !== null &&
            endY !== undefined &&
            endY - startY >= PULL_TO_REFRESH_DISTANCE &&
            data.latestStatus.current !== null &&
            !data.refreshing
          ) {
            void data.refreshCameras(data.latestStatus.current.homeId);
          }
        }}
        onTouchStart={(event) => {
          touchStartY.current = window.scrollY <= 0 ? event.touches[0]?.clientY ?? null : null;
        }}
      >
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="text-xl font-bold text-ink" id="camera-dashboard-title">
            {strings.cameraDashboard}
          </h2>
          <Button
            disabled={data.refreshing}
            onClick={() => {
              void data.refreshCameras(status.homeId);
            }}
            variant="secondary"
          >
            <Icon className={data.refreshing ? "animate-spin" : undefined} name="refresh" size={18} />
            <span>{data.refreshing ? strings.loading : strings.refresh}</span>
          </Button>
        </div>

        <p aria-live="polite" className="sr-only" role="status">
          {data.refreshAnnouncement}
        </p>

        {data.cameraFailed && (
          <InlineAlert className="mt-4" role="status" tone="warn">
            {strings.cameraDashboardError}
          </InlineAlert>
        )}

        {!data.cameraFailed && cameras.length === 0 && (
          <div className="mt-4">
            <EmptyState
              action={
                <Link className={buttonClasses("primary")} href="/link">
                  <Icon name="link" size={18} />
                  <span>{strings.connectRing}</span>
                </Link>
              }
              description={strings.noCoveredCameras}
              pose="wave"
            />
          </div>
        )}

        {cameras.length > 0 && (
          <div className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {cameras.map((camera) => {
              const presentation = getCameraStatusPresentation(camera.status, camera.viewChanged);
              const isSelected = data.selectedCameraId === camera.deviceId;
              return (
                <button
                  key={camera.deviceId}
                  aria-pressed={isSelected}
                  className={`group overflow-hidden rounded-card border bg-surface text-left shadow-card transition-colors pressable ${
                    isSelected
                      ? "border-accent ring-2 ring-accent/35"
                      : "border-line hover:border-accent/50"
                  }`}
                  onClick={() => data.selectCamera(camera)}
                  type="button"
                >
                  {camera.snapshotUrl !== null ? (
                    <img
                      alt={`${camera.name} snapshot`}
                      className="aspect-video w-full bg-surfaceSubtle object-cover"
                      src={camera.snapshotUrl}
                    />
                  ) : (
                    <div className="flex aspect-video w-full flex-col items-center justify-center gap-2 bg-surfaceSubtle px-4 text-center text-sm text-inkMuted">
                      <Icon name="cameraOff" size={24} />
                      <span>{strings.cameraSnapshotUnavailable}</span>
                    </div>
                  )}
                  <div className="flex flex-col gap-2 p-4">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-base font-semibold text-ink">{camera.name}</span>
                      <Icon
                        className="shrink-0 text-inkMuted transition-transform group-hover:translate-x-0.5"
                        name="chevronRight"
                        size={18}
                      />
                    </div>
                    <div>
                      <StatusBadge
                        icon={
                          camera.status === "offline"
                            ? "cameraOff"
                            : camera.status === "needs_light"
                              ? "lightbulb"
                              : camera.viewChanged || camera.status === "needs_attention"
                                ? "alert"
                                : "check"
                        }
                        label={strings[presentation.labelKey]}
                        tone={presentation.tone}
                      />
                    </div>
                  </div>
                </button>
              );
            })}
          </div>
        )}

        {selectedCamera !== null && (() => {
          const selectedMeta = getCameraStatusPresentation(
            selectedCamera.status,
            selectedCamera.viewChanged,
          );
          return (
            <section
              aria-label={strings.selectedCameraDetails(selectedCamera.name)}
              className="mt-6 rounded-card border border-line bg-surfaceSubtle p-4 sm:p-5"
            >
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h3 className="text-lg font-bold text-ink">{selectedCamera.name}</h3>
                <StatusBadge label={strings[selectedMeta.labelKey]} tone={selectedMeta.tone} />
              </div>

              {selectedCamera.snapshotUrl !== null && (
                <img
                  alt={`${selectedCamera.name} latest snapshot`}
                  className="mt-4 aspect-video w-full rounded-control bg-bg object-contain"
                  src={selectedCamera.snapshotUrl}
                />
              )}

              <div className="mt-3 flex flex-col gap-1 text-sm text-inkMuted">
                {selectedCamera.snapshotUrl !== null && selectedCamera.snapshotCapturedAt !== null && (
                  <p className="tabular-nums">
                    {strings.cameraSnapshotTaken(
                      formatInHomeTimezone(selectedCamera.snapshotCapturedAt, status.timezone),
                    )}
                  </p>
                )}
                {selectedCamera.snapshotUrl !== null && selectedCamera.snapshotCapturedAt === null && (
                  <p>{strings.cameraSnapshotTimeUnavailable}</p>
                )}
                <p>{strings.cameraHistoryNotice}</p>
              </div>

              {data.acceptViewFailed && (
                <InlineAlert className="mt-3" role="status" tone="warn">
                  {strings.cameraAcceptNewViewError}
                </InlineAlert>
              )}

              {data.acceptedViewPreview !== null && (
                <figure className="mt-4 rounded-control border border-line bg-surface p-3">
                  <img
                    alt={`${selectedCamera.name} confirmed new view`}
                    className="aspect-video w-full rounded-control object-contain"
                    src={data.acceptedViewPreview.url}
                  />
                  <figcaption className="mt-2 tabular-nums text-sm text-inkMuted">
                    {strings.cameraSnapshotTaken(
                      formatInHomeTimezone(data.acceptedViewPreview.capturedAt, status.timezone),
                    )}
                  </figcaption>
                </figure>
              )}

              {data.snapshotRefreshFailed && (
                <InlineAlert className="mt-3" role="status" tone="warn">
                  {strings.cameraSnapshotRefreshError}
                </InlineAlert>
              )}

              <div className="mt-4 flex flex-wrap gap-3">
                {data.liveTicket === null && (
                  <Button
                    disabled={!selectedCamera.online || data.liveStarting}
                    onClick={() => {
                      void data.startLive(selectedCamera);
                    }}
                    variant="primary"
                  >
                    <Icon name="video" size={18} />
                    <span>{data.liveStarting ? strings.liveConnecting : strings.cameraLive}</span>
                  </Button>
                )}
                <Button
                  onClick={() => {
                    void data.refreshSnapshot(selectedCamera);
                  }}
                  variant="secondary"
                >
                  <Icon name="refresh" size={18} />
                  <span>{strings.cameraRefreshSnapshot}</span>
                </Button>
                {selectedCamera.viewChanged && (
                  <Button
                    disabled={!selectedCamera.online}
                    onClick={() => {
                      void data.acceptChangedView(selectedCamera);
                    }}
                    variant="secondary"
                  >
                    <Icon name="check" size={18} />
                    <span>{strings.cameraAcceptNewView}</span>
                  </Button>
                )}
              </div>

              {data.liveTicket !== null && (
                <div className="mt-4">
                  <LiveCameraView
                    key={selectedCamera.deviceId}
                    onOffline={data.markSelectedCameraOffline}
                    ticket={data.liveTicket}
                  />
                </div>
              )}

              {data.liveIssue !== null && (
                <InlineAlert className="mt-3" role="status" tone="warn">
                  {data.liveIssue === "offline" ? strings.liveOffline : strings.cameraLiveStartError}
                </InlineAlert>
              )}
            </section>
          );
        })()}
      </Card>

      {/* Home name */}
      <Card aria-labelledby="home-name-title" as="article" className="p-5 sm:p-6">
        <h2 className="text-lg font-bold text-ink" id="home-name-title">
          {strings.homeNameTitle}
        </h2>
        <form
          className="mt-4 flex flex-wrap items-end gap-3"
          onSubmit={(event) => {
            void data.saveHomeName(event);
          }}
        >
          <label className="grid min-w-44 flex-1 gap-2 text-sm font-semibold text-ink">
            {strings.homeNameLabel}
            <input
              className="px-3.5 text-base font-normal"
              maxLength={80}
              onChange={(event) => data.updateHomeNameInput(event.target.value)}
              required
              type="text"
              value={data.homeName}
            />
          </label>
          <Button
            disabled={data.homeNameBusy || data.homeName.trim().length === 0}
            type="submit"
            variant="secondary"
          >
            {data.homeNameBusy ? strings.homeNameSaving : strings.homeNameSave}
          </Button>
        </form>
        {data.homeNameSaved && (
          <InlineAlert className="mt-3" role="status" tone="ok">
            {strings.homeNameSaved}
          </InlineAlert>
        )}
        {data.homeNameFailed && (
          <InlineAlert className="mt-3" role="alert" tone="warn">
            {strings.homeNameError}
          </InlineAlert>
        )}
      </Card>

      {/* Collapsible consent & Change Assistant */}
      <details className="card group overflow-hidden">
        <summary className="flex min-h-touch cursor-pointer list-none items-center justify-between gap-3 p-5 text-base font-bold text-ink sm:p-6">
          <span className="flex items-center gap-2.5">
            <Icon className="text-accent" name="shield" size={20} />
            <span>{strings.homeSettingsGroup}</span>
          </span>
          <Icon
            className="shrink-0 text-inkMuted transition-transform group-open:rotate-180"
            name="chevronDown"
            size={20}
          />
        </summary>
        <div className="grid gap-5 border-t border-line p-5 sm:grid-cols-2 sm:p-6">
          <CameraConsent homeId={status.homeId} />
          <VirtualSensorConsent homeId={status.homeId} />
          <ChangeAssistant homeId={status.homeId} />
        </div>
      </details>
    </section>
  );
}
