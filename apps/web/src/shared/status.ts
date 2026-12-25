import type { StatusTone } from "@/shared/design-tokens";

export type CameraStatusKey = "online" | "offline" | "needs_attention" | "needs_light";
export type RingLinkStatusKey = "active" | "pending" | "broken" | "unlinked";
export type PackageWaitingStatusKey =
  | "disabled"
  | "consent_required"
  | "cant_confirm"
  | "checking"
  | "waiting"
  | "clear";
export type ConfirmationStatusKey =
  | "pending"
  | "approved"
  | "declined"
  | "expired"
  | "superseded"
  | "applied";

export type StatusPresentation = Readonly<{
  tone: StatusTone;
  labelKey:
    | "cameraOnline"
    | "cameraOffline"
    | "cameraNeedsLight"
    | "cameraNeedsAttention"
    | "cameraViewChanged"
    | "ringActive"
    | "ringPending"
    | "ringBroken"
    | "ringUnlinked"
    | "packageWaiting"
    | "packageCantConfirm"
    | "packageConsentRequired"
    | "packageChecking"
    | "packageClear"
    | "packageDisabled";
  mascotPose?: "clear" | "package" | "lantern" | "zzz" | "inspect";
}>;

export function getCameraStatusPresentation(
  status: CameraStatusKey,
  viewChanged: boolean,
): StatusPresentation {
  if (status === "offline") return { tone: "danger", labelKey: "cameraOffline", mascotPose: "zzz" };
  if (status === "needs_light") return { tone: "warn", labelKey: "cameraNeedsLight", mascotPose: "lantern" };
  if (viewChanged) return { tone: "warn", labelKey: "cameraViewChanged", mascotPose: "inspect" };
  if (status === "needs_attention") return { tone: "warn", labelKey: "cameraNeedsAttention", mascotPose: "inspect" };
  return { tone: "ok", labelKey: "cameraOnline", mascotPose: "clear" };
}

export function getRingStatusPresentation(status: RingLinkStatusKey): StatusPresentation {
  switch (status) {
    case "active":
      return { tone: "ok", labelKey: "ringActive" };
    case "pending":
      return { tone: "accent", labelKey: "ringPending" };
    case "broken":
      return { tone: "danger", labelKey: "ringBroken" };
    case "unlinked":
      return { tone: "neutral", labelKey: "ringUnlinked" };
  }
}

export function getPackageStatusPresentation(status: PackageWaitingStatusKey): StatusPresentation {
  switch (status) {
    case "waiting":
      return { tone: "warn", labelKey: "packageWaiting", mascotPose: "package" };
    case "cant_confirm":
      return { tone: "warn", labelKey: "packageCantConfirm", mascotPose: "inspect" };
    case "consent_required":
      return { tone: "accent", labelKey: "packageConsentRequired", mascotPose: "inspect" };
    case "checking":
      return { tone: "accent", labelKey: "packageChecking", mascotPose: "inspect" };
    case "clear":
      return { tone: "ok", labelKey: "packageClear", mascotPose: "clear" };
    case "disabled":
      return { tone: "neutral", labelKey: "packageDisabled", mascotPose: "zzz" };
  }
}

export function getConfirmationTone(status: ConfirmationStatusKey): StatusTone {
  switch (status) {
    case "pending":
      return "accent";
    case "approved":
    case "applied":
      return "ok";
    case "declined":
      return "danger";
    case "expired":
    case "superseded":
      return "warn";
  }
}
