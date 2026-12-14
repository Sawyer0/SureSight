import { z } from "zod";

const ApiErrorSchema = z.object({ detail: z.unknown().optional() });
const AuthenticatedSchema = z.object({ user_id: z.string().uuid() });
const HomeStatusSchema = z.object({
  homeId: z.string().uuid(),
  timezone: z.string().min(1),
  ring: z.object({ status: z.enum(["active", "broken", "unlinked", "pending"]) }),
  packageWaiting: z.object({ enabled: z.boolean(), status: z.enum(["disabled", "consent_required", "setup_required", "cant_confirm", "checking", "waiting", "clear"]) }),
});
const AuthResponseSchema = z.object({ status: z.string() });
const ConfirmationSchema = z.object({
  id: z.string().uuid(),
  status: z.enum(["pending", "approved", "declined", "expired", "superseded", "applied"]),
  summary: z.string().min(1),
  requestedBy: z.string().min(1),
  expiresAt: z.string().datetime({ offset: true }),
  timezone: z.string().min(1),
});
const ConfirmationResponseSchema = z.object({
  status: z.enum(["pending", "approved", "declined", "expired", "superseded", "applied"]),
});
const AgentCardSchema = z.object({
  kind: z.literal("camera_look"),
  message: z.string().min(1),
  status: z.enum(["clear", "unclear", "camera_moved", "camera_cant_see"]),
  media_url: z.string().url().nullable(),
});
const ChatConfirmationSchema = z.object({ message: z.string().min(1), url: z.string().url() });
const AccountDeletionResponseSchema = z.object({
  status: z.literal("deleted"), deleted_media_objects: z.number().int().nonnegative(),
  ring_appstore_unlink_required: z.boolean(), confirmation_email_sent: z.boolean(), message: z.string(),
});
const VirtualSensorConsentSchema = z.object({ accepted: z.boolean() });
const PackageCameraSchema = z.object({
  deviceId: z.string().uuid(), name: z.string().min(1), online: z.boolean(),
  powerSource: z.string().min(1), isSolar: z.boolean(), packageWatchEnabled: z.boolean(),
  packageCropBbox: z.tuple([z.number(), z.number(), z.number(), z.number()]).nullable(),
});
const PackageCameraListSchema = z.object({ cameras: z.array(PackageCameraSchema) });
const DashboardCameraSchema = z.object({
  deviceId: z.string().uuid(), name: z.string().min(1),
  status: z.enum(["online", "offline", "needs_attention", "needs_light"]), online: z.boolean(),
  powerSource: z.enum(["battery", "wired", "unknown"]),
  viewChanged: z.boolean(),
  snapshotUrl: z.string().url().nullable(),
  snapshotCapturedAt: z.string().datetime({ offset: true }).nullable(),
});
const CameraDashboardSchema = z.object({ cameras: z.array(DashboardCameraSchema) });
const LiveTicketSchema = z.object({ ticket: z.string().min(1) });
const RingCandidatesSchema = z.object({ cameras: z.array(z.object({ device_id: z.string().min(1), name: z.string().min(1), location_id: z.string().min(1) })) });
const RingLinkResultSchema = z.object({ status: z.literal("active"), link_id: z.string().uuid(), camera_ids: z.array(z.string().uuid()), integration_status: z.enum(["completed", "pending"]) });
const ManagedRingCandidatesSchema = z.object({ cameras: z.array(z.object({ device_id: z.string().min(1), name: z.string().min(1), location_id: z.string().min(1), added_to_suresight: z.boolean(), subscription_covered: z.boolean() })) });
const PackagePreviewSchema = z.object({ ticket: z.string().min(1), camera_name: z.string().min(1) });
const CameraVirtualSensorChangeResultSchema = z.object({ status: z.literal("applied") });
const PushSubscriptionSchema = z.object({ subscription_id: z.string().uuid() });
const PushRemovalSchema = z.object({ removed: z.boolean() });
const QuietHoursSchema = z.object({ start: z.string().regex(/^(?:[01]\d|2[0-3]):[0-5]\d$/), end: z.string().regex(/^(?:[01]\d|2[0-3]):[0-5]\d$/) }).nullable();
const ConditionAlertSettingsSchema = z.object({
  push_enabled: z.boolean(), email_enabled: z.boolean(), email_verified: z.boolean(),
  quiet_hours: QuietHoursSchema, package_wait_hours: z.number().int().min(1).max(24),
});
const DashboardActivitySchema = z.object({
  alerts: z.array(z.object({
    event_id: z.string().uuid(), condition: z.string().min(1),
    transition: z.enum(["opened", "recovered", "reminder"]), camera_name: z.string().min(1),
    message: z.string().min(1), delivered_at: z.string().datetime({ offset: true }),
    channel: z.enum(["push", "email"]),
  })),
  coverage_checks: z.array(z.object({
    camera_name: z.string().min(1), outcome: z.string().min(1),
    checked_at: z.string().datetime({ offset: true }),
  })),
});
const LiveSessionSchema = z.object({
  session_id: z.string().uuid(),
  answer_sdp: z.string().min(1),
  expires_in_seconds: z.number().int().positive().max(60),
});
const AuthMeSchema = z.object({
  user_id: z.string().uuid(),
  email: z.string().email(),
  memberships: z.array(z.object({
    home_id: z.string().uuid(),
    member_id: z.string().uuid(),
    role: z.string(),
    is_person_at_home: z.boolean(),
  })),
});

export type HomeStatus = z.infer<typeof HomeStatusSchema>;
export type Confirmation = z.infer<typeof ConfirmationSchema>;
export type AgentCard = z.infer<typeof AgentCardSchema>;
export type AuthMe = z.infer<typeof AuthMeSchema>;
export type LiveSession = z.infer<typeof LiveSessionSchema>;
export type PackageCamera = z.infer<typeof PackageCameraSchema>;
export type DashboardCamera = z.infer<typeof DashboardCameraSchema>;
export type CameraVirtualSensorChange = {
  package_watch_enabled?: boolean;
  is_solar?: boolean;
  package_crop_bbox?: [number, number, number, number] | null;
};

function apiOrigin(): string {
  const origin = process.env.NEXT_PUBLIC_SURESIGHT_API_URL;
  if (origin === undefined || origin.trim() === "") throw new Error("NEXT_PUBLIC_SURESIGHT_API_URL must be configured");
  const parsed = z.string().url().parse(origin);
  const endpoint = new URL(parsed);
  const isLocal = ["localhost", "127.0.0.1", "[::1]"].includes(endpoint.hostname);
  if (endpoint.protocol !== "https:" && !isLocal) throw new Error("NEXT_PUBLIC_SURESIGHT_API_URL must use HTTPS");
  return parsed.replace(/\/$/, "");
}

async function request<T>(path: string, schema: z.ZodType<T>, init?: RequestInit): Promise<T> {
  const response = await fetch(`${apiOrigin()}${path}`, { ...init, credentials: "include", headers: { Accept: "application/json", ...init?.headers } });
  if (!response.ok) {
    let detail = `Request failed (${response.status})`;
    try {
      const parsed = ApiErrorSchema.safeParse(await response.json());
      if (parsed.success && typeof parsed.data.detail === "string") detail = parsed.data.detail;
    } catch (error) {
      if (!(error instanceof SyntaxError)) throw error;
    }
    throw new ApiHttpError(detail, response.status);
  }
  return schema.parse(await response.json());
}

class ApiHttpError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

export const api = {
  async streamChat(
    homeId: string,
    message: string,
    threadId: string | null,
    onCard: (card: AgentCard) => void,
    onConfirmation: (confirmation: z.infer<typeof ChatConfirmationSchema>) => void,
  ): Promise<string> {
    const response = await fetch(`${apiOrigin()}/chat`, {
      method: "POST",
      credentials: "include",
      headers: { Accept: "text/event-stream", "Content-Type": "application/json" },
      body: JSON.stringify({
        home_id: z.string().uuid().parse(homeId),
        message: z.string().min(1).max(8000).parse(message),
        ...(threadId === null ? {} : { thread_id: threadId }),
      }),
    });
    if (!response.ok) throw new ApiHttpError(`Request failed (${response.status})`, response.status);
    if (response.body === null) throw new Error("Chat response stream is unavailable");
    const nextThreadId = response.headers.get("X-SureSight-Thread-ID");
    if (nextThreadId === null || nextThreadId.trim() === "") {
      throw new Error("Chat response did not include its verified thread ID");
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const { done, value } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      const frames = buffer.split(/\r?\n\r?\n/);
      buffer = frames.pop() ?? "";
      for (const frame of frames) dispatchChatFrame(frame, onCard, onConfirmation);
      if (done) break;
    }
    if (buffer.trim() !== "") dispatchChatFrame(buffer, onCard, onConfirmation);
    return nextThreadId;
  },
  confirmation(id: string): Promise<Confirmation> {
    return request(`/confirm/${encodeURIComponent(z.string().uuid().parse(id))}`, ConfirmationSchema);
  },
  respondToConfirmation(id: string, action: "accept" | "decline"): Promise<z.infer<typeof ConfirmationResponseSchema>> {
    return request(`/confirm/${encodeURIComponent(z.string().uuid().parse(id))}`, ConfirmationResponseSchema, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action }),
    });
  },
  startLiveSession(ticket: string, offerSdp: string): Promise<LiveSession> {
    const cameraId = cameraIdFromLiveTicket(ticket);
    return request(`/v1/live/${encodeURIComponent(cameraId)}/sessions`, LiveSessionSchema, {
      method: "POST",
      headers: { "Content-Type": "application/sdp", "X-SureSight-Live-View-Ticket": ticket },
      body: offerSdp,
    });
  },
  async stopLiveSession(sessionId: string): Promise<void> {
    const response = await fetch(`${apiOrigin()}/v1/live/sessions/${encodeURIComponent(z.string().uuid().parse(sessionId))}`, {
      method: "DELETE", credentials: "include", keepalive: true, headers: { Accept: "application/json" },
    });
    if (!response.ok && response.status !== 204) throw new Error(`Request failed (${response.status})`);
  },
  requestEmailCode(email: string): Promise<{ status: string }> {
    return request("/auth/login", AuthResponseSchema, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email }),
    });
  },
  verifyEmailCode(email: string, code: string): Promise<{ user_id: string }> {
    return request("/auth/verify", AuthenticatedSchema, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email, code }),
    });
  },
  me(): Promise<AuthMe> { return request("/auth/me", AuthMeSchema); },
  deleteAccount(homeId: string, confirmationPhrase: string): Promise<z.infer<typeof AccountDeletionResponseSchema>> {
    return request("/account", AccountDeletionResponseSchema, {
      method: "DELETE", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ home_id: z.string().uuid().parse(homeId), confirmation_phrase: confirmationPhrase }),
    });
  },
  async logout(): Promise<void> {
    const response = await fetch(`${apiOrigin()}/auth/logout`, {
      method: "POST", credentials: "include", headers: { Accept: "application/json" },
    });
    if (!response.ok && response.status !== 204) throw new Error(`Request failed (${response.status})`);
  },
  registerPushSubscription(homeId: string, subscription: PushSubscription): Promise<{ subscription_id: string }> {
    const serialized = subscription.toJSON();
    if (!serialized.endpoint || !serialized.keys?.p256dh || !serialized.keys.auth) {
      throw new Error("The browser returned an incomplete push subscription");
    }
    return request("/push/subscriptions", PushSubscriptionSchema, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ home_id: z.string().uuid().parse(homeId), endpoint: serialized.endpoint,
        p256dh: serialized.keys.p256dh, auth: serialized.keys.auth }),
    });
  },
  removePushSubscription(homeId: string, endpoint: string): Promise<{ removed: boolean }> {
    return request("/push/subscriptions", PushRemovalSchema, {
      method: "DELETE", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ home_id: z.string().uuid().parse(homeId), endpoint }),
    });
  },
  conditionAlertSettings(homeId: string): Promise<z.infer<typeof ConditionAlertSettingsSchema>> {
    return request(`/homes/${encodeURIComponent(z.string().uuid().parse(homeId))}/condition-alert-settings`, ConditionAlertSettingsSchema);
  },
  dashboardActivity(homeId: string): Promise<z.infer<typeof DashboardActivitySchema>> {
    return request(`/homes/${encodeURIComponent(z.string().uuid().parse(homeId))}/activity`, DashboardActivitySchema);
  },
  updateConditionAlertSettings(
    homeId: string,
    value: z.infer<typeof ConditionAlertSettingsSchema>,
  ): Promise<z.infer<typeof ConditionAlertSettingsSchema>> {
    return request(`/homes/${encodeURIComponent(z.string().uuid().parse(homeId))}/condition-alert-settings`, ConditionAlertSettingsSchema, {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        push_enabled: value.push_enabled,
        email_enabled: value.email_enabled,
        quiet_hours: value.quiet_hours,
        package_wait_hours: value.package_wait_hours,
      }),
    });
  },
  httpStatus(error: unknown): number | null {
    return error instanceof ApiHttpError ? error.status : null;
  },
  homeStatus(): Promise<HomeStatus> { return request("/home/status", HomeStatusSchema); },
  ringCameraCandidates(homeId: string, time: number, nonce: string): Promise<z.infer<typeof RingCandidatesSchema>> {
    return request("/ring/candidates", RingCandidatesSchema, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ home_id: z.string().uuid().parse(homeId), time, nonce }),
    });
  },
  completeRingLink(homeId: string, time: number, nonce: string, cameraDeviceIds: string[]): Promise<z.infer<typeof RingLinkResultSchema>> {
    return request("/link", RingLinkResultSchema, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ home_id: z.string().uuid().parse(homeId), time, nonce, camera_device_ids: cameraDeviceIds }),
    });
  },
  ringManagedCameraCandidates(homeId: string): Promise<z.infer<typeof ManagedRingCandidatesSchema>> {
    return request(`/homes/${encodeURIComponent(z.string().uuid().parse(homeId))}/ring/cameras`, ManagedRingCandidatesSchema);
  },
  addRingCamera(homeId: string, deviceId: string): Promise<{ status: "added" }> {
    const result = z.object({ status: z.literal("added") });
    return request(`/homes/${encodeURIComponent(z.string().uuid().parse(homeId))}/ring/cameras`, result, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ device_id: z.string().min(1).parse(deviceId) }),
    });
  },
  cameraDashboard(homeId: string): Promise<{ cameras: DashboardCamera[] }> {
    return request(
      `/homes/${encodeURIComponent(z.string().uuid().parse(homeId))}/camera-dashboard`,
      CameraDashboardSchema,
    );
  },
  refreshCameraSnapshot(homeId: string, deviceId: string): Promise<DashboardCamera> {
    return request(
      `/homes/${encodeURIComponent(z.string().uuid().parse(homeId))}/cameras/${encodeURIComponent(z.string().uuid().parse(deviceId))}/snapshot`,
      DashboardCameraSchema,
      { method: "POST" },
    );
  },
  async acceptCameraView(homeId: string, deviceId: string): Promise<{ frame: Blob; capturedAt: string }> {
    const response = await fetch(
      `${apiOrigin()}/homes/${encodeURIComponent(z.string().uuid().parse(homeId))}/cameras/${encodeURIComponent(z.string().uuid().parse(deviceId))}/accept-view`,
      { method: "POST", credentials: "include", headers: { Accept: "image/jpeg" } },
    );
    if (!response.ok) throw new ApiHttpError(`Request failed (${response.status})`, response.status);
    if (response.headers.get("Content-Type")?.split(";")[0]?.trim() !== "image/jpeg") {
      throw new Error("Camera view response was not a JPEG image");
    }
    const capturedAt = response.headers.get("X-SureSight-Captured-At");
    if (capturedAt === null || Number.isNaN(Date.parse(capturedAt))) {
      throw new Error("Camera view response is missing its capture time");
    }
    return { frame: await response.blob(), capturedAt };
  },
  cameraLiveTicket(homeId: string, deviceId: string): Promise<{ ticket: string }> {
    return request(
      `/homes/${encodeURIComponent(z.string().uuid().parse(homeId))}/cameras/${encodeURIComponent(z.string().uuid().parse(deviceId))}/live-ticket`,
      LiveTicketSchema,
      { method: "POST" },
    );
  },
  virtualSensorConsent(homeId: string): Promise<{ accepted: boolean }> {
    return request(`/homes/${encodeURIComponent(z.string().uuid().parse(homeId))}/consent/virtual-sensors`, VirtualSensorConsentSchema);
  },
  setVirtualSensorConsent(homeId: string, accepted: boolean): Promise<{ accepted: boolean }> {
    return request(`/homes/${encodeURIComponent(z.string().uuid().parse(homeId))}/consent/virtual-sensors`, VirtualSensorConsentSchema, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ accepted }),
    });
  },
  cameraConsent(homeId: string): Promise<{ accepted: boolean }> {
    return request(`/homes/${encodeURIComponent(z.string().uuid().parse(homeId))}/consent/camera-access`, VirtualSensorConsentSchema);
  },
  setCameraConsent(homeId: string, accepted: boolean): Promise<{ accepted: boolean }> {
    return request(`/homes/${encodeURIComponent(z.string().uuid().parse(homeId))}/consent/camera-access`, VirtualSensorConsentSchema, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ accepted }),
    });
  },
  packageCameras(homeId: string): Promise<{ cameras: PackageCamera[] }> {
    return request(
      `/homes/${encodeURIComponent(z.string().uuid().parse(homeId))}/package-watch/cameras`,
      PackageCameraListSchema,
    );
  },
  packagePreviewTicket(homeId: string, deviceId: string): Promise<{ ticket: string; camera_name: string }> {
    return request(
      `/homes/${encodeURIComponent(z.string().uuid().parse(homeId))}/package-watch/cameras/${encodeURIComponent(z.string().uuid().parse(deviceId))}/preview`,
      PackagePreviewSchema,
      { method: "POST" },
    );
  },
  requestCameraVirtualSensorChange(
    homeId: string,
    deviceId: string,
    change: CameraVirtualSensorChange,
  ): Promise<{ status: "applied" }> {
    if (Object.keys(change).length === 0) throw new Error("At least one camera setting is required");
    return request(
      `/homes/${encodeURIComponent(z.string().uuid().parse(homeId))}/package-watch/cameras/${encodeURIComponent(z.string().uuid().parse(deviceId))}`,
      CameraVirtualSensorChangeResultSchema,
      { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(change) },
    );
  },
};

function dispatchChatFrame(
  frame: string,
  onCard: (card: AgentCard) => void,
  onConfirmation: (confirmation: z.infer<typeof ChatConfirmationSchema>) => void,
): void {
  let eventName = "message";
  const data: string[] = [];
  for (const line of frame.split(/\r?\n/)) {
    if (line.startsWith("event:")) eventName = line.slice(6).trim();
    if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
  }
  if (data.length === 0) return;
  const payload: unknown = JSON.parse(data.join("\n"));
  if (eventName === "card") onCard(AgentCardSchema.parse(payload));
  if (eventName === "confirmation") onConfirmation(ChatConfirmationSchema.parse(payload));
  if (eventName === "error") {
    const error = z.object({ message: z.string() }).parse(payload);
    throw new Error(error.message);
  }
}

function cameraIdFromLiveTicket(ticket: string): string {
  const payload = ticket.split(".")[1];
  if (payload === undefined) throw new Error("The live-view link is invalid");
  try {
    const base64 = payload.replaceAll("-", "+").replaceAll("_", "/");
    const binary = atob(base64.padEnd(Math.ceil(base64.length / 4) * 4, "="));
    const bytes = Uint8Array.from(binary, (character) => character.charCodeAt(0));
    const parsed = z.object({ camera_id: z.string().uuid() }).parse(JSON.parse(new TextDecoder().decode(bytes)));
    return parsed.camera_id;
  } catch {
    throw new Error("The live-view link is invalid");
  }
}
