import { expect, test } from "@playwright/test";

const userId = "5b8158a1-6fa1-44f8-86f4-a8b810b50f24";
const homeId = "d7d385b1-6e30-4a81-9fe0-10d114819409";

test("push opt-in is explicit and configuration errors are visible on phone and desktop", async ({ page }) => {
  await page.addInitScript(() => {
    Object.defineProperty(Notification, "permission", {
      configurable: true,
      value: "default",
    });
    Object.defineProperty(Notification, "requestPermission", {
      configurable: true,
      value: async () => {
        window.name = `${window.name}|permission-requested`;
        return "default";
      },
    });
  });
  await page.route("http://127.0.0.1:8001/auth/me", async (route) => route.fulfill({ json: {
    user_id: userId, email: "member@example.test", memberships: [{ home_id: homeId, member_id: userId, role: "holder", is_person_at_home: false }],
    phone_e164: null, phone_verified_at: null,
  } }));
  for (const viewport of [{ width: 390, height: 844 }, { width: 1280, height: 800 }]) {
    await page.setViewportSize(viewport);
    await page.goto("/settings");
    await expect(page.getByRole("heading", { name: "Browser notifications" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Turn on browser notifications" })).toBeVisible();
    expect(await page.evaluate(() => window.name)).not.toContain("permission-requested");
    await page.getByRole("button", { name: "Turn on browser notifications" }).click();
    await expect(page.getByText("Browser notifications are not configured for this site.")).toBeVisible();
    expect(await page.evaluate(() => window.name)).not.toContain("permission-requested");
  }
});

test("denied browser permission explains how to re-enable notifications", async ({ page }) => {
  await page.addInitScript(() => {
    Object.defineProperty(Notification, "permission", {
      configurable: true,
      value: "denied",
    });
    Object.defineProperty(Notification, "requestPermission", {
      configurable: true,
      value: async () => "denied",
    });
  });
  await page.route("http://127.0.0.1:8001/auth/me", async (route) => route.fulfill({ json: {
    user_id: userId, email: "member@example.test", memberships: [{ home_id: homeId, member_id: userId, role: "holder", is_person_at_home: false }],
    phone_e164: null, phone_verified_at: null,
  } }));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/settings");
  await page.getByRole("button", { name: "Turn on browser notifications" }).click();
  await expect(page.getByText("Browser notifications are blocked in this browser's site settings.")).toBeVisible();
  await expect(page.getByText("Browser notifications are not configured for this site.")).toHaveCount(0);
});
