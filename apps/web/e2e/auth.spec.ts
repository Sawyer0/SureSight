import { expect, test } from "@playwright/test";

const memberId = "5b8158a1-6fa1-44f8-86f4-a8b810b50f24";

test("email code sign-in and sign-out work at phone and desktop sizes", async ({ page }) => {
  await page.route("**/auth/login", async (route) => route.fulfill({ status: 202, json: { status: "If the address can sign in, a code will be sent" } }));
  await page.route("**/auth/verify", async (route) => route.fulfill({ json: { user_id: memberId } }));
  await page.route("**/auth/me", async (route) => route.fulfill({ json: {
    user_id: memberId, email: "member@example.test", memberships: [],
  } }));
  await page.route("**/auth/logout", async (route) => route.fulfill({ status: 204 }));
  await page.route("**/home/status", async (route) => route.fulfill({ json: {
    homeId: memberId, name: "Ring Home", timezone: "America/New_York", ring: { status: "unlinked" },
    packageWaiting: { enabled: false, status: "disabled" },
  } }));
  for (const viewport of [{ width: 390, height: 844 }, { width: 1280, height: 800 }]) {
    await page.setViewportSize(viewport);
    await page.goto("/login");
    await page.getByLabel("Email address").fill("member@example.test");
    await page.getByRole("button", { name: "Send sign-in code" }).click();
    await expect(page.getByText("If the address can sign in, a code will be sent.")).toBeVisible();
    await page.getByLabel("Six-digit code").fill("123456");
    await page.getByRole("button", { name: "Verify code" }).click();
    await expect(page).toHaveURL(/\/$/);
    if (viewport.width < 768) {
      await page.getByRole("link", { name: "Settings" }).click();
      await expect(page).toHaveURL(/\/settings$/);
    }
    await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(page).toHaveURL(/\/login$/);
  }
});
