import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  use: { baseURL: "http://127.0.0.1:3000", ...devices["Desktop Chrome"] },
  webServer: {
    command: "npm run dev",
    url: "http://127.0.0.1:3000",
    reuseExistingServer: !process.env.CI,
    env: { NEXT_PUBLIC_SURESIGHT_API_URL: "http://127.0.0.1:8001", NEXT_PUBLIC_SURESIGHT_VAPID_PUBLIC_KEY: "" },
  },
});
