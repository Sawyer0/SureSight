import { z } from "zod";

const ClearPackageWaitingSchema = z.object({
  status: z.enum(["cleared", "unchanged"]),
  cameras_cleared: z.number().int().nonnegative(),
});

export type ClearPackageWaitingResult = z.infer<typeof ClearPackageWaitingSchema>;

function apiOrigin(): string {
  const configuredOrigin = process.env.NEXT_PUBLIC_SURESIGHT_API_URL;
  if (configuredOrigin === undefined || configuredOrigin.trim() === "") {
    throw new Error("NEXT_PUBLIC_SURESIGHT_API_URL must be configured");
  }
  const parsedOrigin = z.string().url().parse(configuredOrigin);
  const endpoint = new URL(parsedOrigin);
  const isLocal = ["localhost", "127.0.0.1", "[::1]"].includes(endpoint.hostname);
  if (endpoint.protocol !== "https:" && !isLocal) {
    throw new Error("NEXT_PUBLIC_SURESIGHT_API_URL must use HTTPS");
  }
  return parsedOrigin.replace(/\/$/, "");
}

export async function clearPackageWaiting(homeId: string): Promise<ClearPackageWaitingResult> {
  const id = z.string().uuid().parse(homeId);
  const result = await fetch(
    `${apiOrigin()}/homes/${encodeURIComponent(id)}/package-watch/clear`,
    { method: "POST", credentials: "include", headers: { Accept: "application/json" } },
  );
  if (!result.ok) throw new Error(`Package Waiting could not be cleared (${result.status})`);
  return ClearPackageWaitingSchema.parse(await result.json());
}
