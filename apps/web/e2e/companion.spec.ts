import { expect, test } from "@playwright/test";

test("link page fits phone and desktop layouts", async ({ page }) => {
  for (const viewport of [{ width: 390, height: 844 }, { width: 1280, height: 800 }]) {
    await page.setViewportSize(viewport);
    await page.goto("/link");
    await expect(page.getByRole("heading", { name: "Connect your cameras" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Open camera app store" })).toBeVisible();
  }
});
