import { expect, test } from "@playwright/test";

const confirmationId = "b46ad4a6-1f6c-4c29-b5c5-73b880317f23";

test("link page fits phone and desktop layouts", async ({ page }) => {
  for (const viewport of [{ width: 390, height: 844 }, { width: 1280, height: 800 }]) {
    await page.setViewportSize(viewport);
    await page.goto("/link");
    await expect(page.getByRole("heading", { name: "Connect your Ring home" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Open Ring Appstore" })).toBeVisible();
  }
});

test("confirmation waits for explicit action at phone and desktop sizes", async ({ page }) => {
  await page.route(`http://127.0.0.1:8001/confirm/${confirmationId}`, async (route) => {
    if (route.request().method() === "POST") {
      await route.fulfill({ json: { status: "approved" } });
      return;
    }
    await route.fulfill({ json: {
      id: confirmationId, status: "pending", summary: "Pause check-ins for one day",
      requestedBy: "Home holder", expiresAt: "2026-12-09T16:00:00Z", timezone: "America/New_York",
    } });
  });
  for (const viewport of [{ width: 390, height: 844 }, { width: 1280, height: 800 }]) {
    await page.setViewportSize(viewport);
    await page.goto(`/confirm/${confirmationId}`);
    await expect(page.getByText("Pause check-ins for one day")).toBeVisible();
    await expect(page.getByRole("button", { name: "Approve change" })).toBeVisible();
  }
});
