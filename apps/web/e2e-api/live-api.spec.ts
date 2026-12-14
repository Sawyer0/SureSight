import { randomUUID } from "node:crypto";
import { expect, test } from "@playwright/test";

const apiOrigin = process.env.SURESIGHT_WEB_E2E_API_ORIGIN;
if (apiOrigin === undefined || apiOrigin.trim() === "") {
  throw new Error("SURESIGHT_WEB_E2E_API_ORIGIN must be configured");
}

test("browser signs in and loads the account holder's home through FastAPI", async ({ page, request }) => {
  test.setTimeout(60_000);
  page.setDefaultTimeout(5_000);
  const email = `web-e2e-${randomUUID()}@example.test`;
  const scenarioResponse = await request.post(`${apiOrigin}/__e2e/scenario`, { data: { email } });
  expect(scenarioResponse.status()).toBe(200);
  const scenario = await scenarioResponse.json() as {
    email: string;
    home_id: string;
  };
  expect(scenario.email).toBe(email);

  try {
    await test.step("sign in through the browser", async () => {
    await page.goto("/login");
    await page.getByLabel("Email address").fill(email);
    await page.getByRole("button", { name: "Send sign-in code" }).click();
    await expect(page.getByText("If the address can sign in, a code will be sent.")).toBeVisible();

    const mailboxResponse = await request.get(`${apiOrigin}/__e2e/mailbox`);
    expect(mailboxResponse.status()).toBe(200);
    const { code } = await mailboxResponse.json() as { code: string };
    expect(code).toMatch(/^\d{6}$/);
    await page.getByLabel("Six-digit code").fill(code);
    await page.getByRole("button", { name: "Verify code" }).click();
    await expect(page).toHaveURL(/\/$/);
    await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
    });

    await test.step("load the authenticated home status", async () => {
    await expect(page.getByText("America/New_York")).toBeVisible();
    await expect(page.getByRole("heading", { name: "Your camera status" })).toBeVisible();
    await expect(page.getByText("Not connected")).toBeVisible();
    });

    await test.step("invalidate the session on sign-out", async () => {
    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(page).toHaveURL(/\/login$/);
    });
  } finally {
    await fetch(`${apiOrigin}/__e2e/cleanup`, { method: "POST" });
  }
});
