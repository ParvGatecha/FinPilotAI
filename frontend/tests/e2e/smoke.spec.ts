import { expect, test } from "@playwright/test";

test("redirects home to dashboard and renders auth and settings routes", async ({ page }) => {
  await page.goto("/");
  await expect(page).toHaveURL(/\/dashboard$/);
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Approvals" })).toBeVisible();

  await page.goto("/login");
  await expect(page.getByText("Sign in to FinPilot AI")).toBeVisible();

  await page.goto("/register");
  await expect(page.getByText("Create your FinPilot AI account")).toBeVisible();

  await page.goto("/forgot-password");
  await expect(page.getByText("Reset your password")).toBeVisible();
});
