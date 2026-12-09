import { z } from "zod";

const ApiErrorSchema = z.object({ detail: z.unknown().optional() });
const ConfirmationSchema = z.object({
  id: z.string().uuid(), status: z.enum(["pending", "approved", "declined", "expired", "applied"]),
  summary: z.string().min(1), requestedBy: z.string().min(1),
  expiresAt: z.string().datetime({ offset: true }), timezone: z.string().min(1),
});
const ConfirmationResultSchema = z.object({ status: z.string() });
const HomeStatusSchema = z.object({
  timezone: z.string().min(1),
  checkin: z.object({ status: z.enum(["okay", "due", "missed", "none"]), scheduledFor: z.string().datetime({ offset: true }).nullable() }),
  emergency: z.object({ active: z.boolean() }), ring: z.object({ status: z.enum(["active", "broken", "unlinked", "pending"]) }),
});

export type Confirmation = z.infer<typeof ConfirmationSchema>;
export type HomeStatus = z.infer<typeof HomeStatusSchema>;
export type ConfirmationAction = "accept" | "decline";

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
    throw new Error(detail);
  }
  return schema.parse(await response.json());
}

export const api = {
  confirmation(id: string): Promise<Confirmation> {
    return request(`/confirm/${encodeURIComponent(z.string().uuid().parse(id))}`, ConfirmationSchema);
  },
  respondToConfirmation(id: string, action: ConfirmationAction): Promise<{ status: string }> {
    return request(`/confirm/${encodeURIComponent(z.string().uuid().parse(id))}`, ConfirmationResultSchema, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action }),
    });
  },
  homeStatus(): Promise<HomeStatus> { return request("/home/status", HomeStatusSchema); },
};
