import { expect, test } from "@playwright/test";

const userId = "5b8158a1-6fa1-44f8-86f4-a8b810b50f24";
const homeId = "d7d385b1-6e30-4a81-9fe0-10d114819409";

async function mockMemberSession(page: import("@playwright/test").Page) {
  await page.route("http://127.0.0.1:8001/auth/me", async (route) => route.fulfill({ json: {
    user_id: userId, email: "member@example.test", memberships: [{ home_id: homeId, member_id: userId, role: "holder", is_person_at_home: false }],
    phone_e164: null, phone_verified_at: null,
  } }));
}

test("unconfigured SMS remains unavailable at phone and desktop sizes", async ({ page }) => {
  await mockMemberSession(page);
  await page.route("http://127.0.0.1:8001/auth/phone-challenge", async (route) => route.fulfill({ status: 503, json: { detail: "SMS provider unavailable" } }));
  for (const viewport of [{ width: 390, height: 844 }, { width: 1280, height: 800 }]) {
    await page.setViewportSize(viewport);
    await page.goto("/settings");
    await expect(page.getByRole("heading", { name: "Verify your phone number" })).toBeVisible();
    await page.getByLabel("Phone number in international format").fill("+12025550123");
    await page.getByRole("button", { name: "Send verification code" }).click();
    await expect(page.getByText("Phone verification is unavailable while SMS delivery is not configured.")).toBeVisible();
  }
});

test("phone challenge errors, attempt limit, resend, and verification are clear", async ({ page }) => {
  let attempts = 0;
  let challengeCount = 0;
  await mockMemberSession(page);
  await page.route("http://127.0.0.1:8001/auth/phone-challenge", async (route) => {
    challengeCount += 1;
    attempts = 0;
    await route.fulfill({ status: 202, json: { status: "verification code sent" } });
  });
  await page.route("http://127.0.0.1:8001/auth/phone-verify", async (route) => {
    if (challengeCount > 1) {
      await route.fulfill({ json: { status: "verified" } });
      return;
    }
    attempts += 1;
    if (attempts < 6) {
      await route.fulfill({ status: 400, json: { detail: "Invalid or expired code" } });
      return;
    }
    if (attempts === 6) {
      await route.fulfill({ status: 429, json: { detail: "Attempt limit reached" } });
      return;
    }
    await route.fulfill({ json: { status: "verified" } });
  });
  for (const viewport of [{ width: 390, height: 844 }, { width: 1280, height: 800 }]) {
    attempts = 0;
    challengeCount = 0;
    await page.setViewportSize(viewport);
    await page.goto("/settings");
    await page.getByLabel("Phone number in international format").fill("+12025550123");
    await page.getByRole("button", { name: "Send verification code" }).click();
    await expect(page.getByText("If SMS verification is available, a code will be sent. It expires in 10 minutes.")).toBeVisible();
    for (let attempt = 0; attempt < 6; attempt += 1) {
      await page.getByLabel("Six-digit phone code").fill("123456");
      await page.getByRole("button", { name: "Verify phone number" }).click();
      await expect(page.getByText("We couldn’t verify that number or code. Check your details or wait before trying again.")).toBeVisible();
    }
    await page.getByRole("button", { name: "Use another number or request a new code" }).click();
    await page.getByRole("button", { name: "Send verification code" }).click();
    await page.getByLabel("Six-digit phone code").fill("654321");
    await page.getByRole("button", { name: "Verify phone number" }).click();
    await expect(page.getByText("Phone number verified")).toBeVisible();
  }
});
