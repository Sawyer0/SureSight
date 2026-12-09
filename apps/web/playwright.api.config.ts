import { defineConfig, devices } from "@playwright/test";

const apiOrigin = process.env.SURESIGHT_WEB_E2E_API_ORIGIN;
if (apiOrigin === undefined || apiOrigin.trim() === "") {
  throw new Error("SURESIGHT_WEB_E2E_API_ORIGIN must be configured");
}

export default defineConfig({
  testDir: "./e2e-api",
  use: { baseURL: "http://localhost:3000", ...devices["Desktop Chrome"] },
  webServer: {
    command: "npm run dev",
    url: "http://localhost:3000",
    reuseExistingServer: false,
    env: {
      NEXT_PUBLIC_SURESIGHT_API_URL: apiOrigin,
      NEXT_PUBLIC_SURESIGHT_VAPID_PUBLIC_KEY: "",
    },
  },
});
