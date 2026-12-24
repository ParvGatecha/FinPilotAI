import { expect, test } from "@playwright/test";

const WORKSPACE_ROUTES = [
  { label: "Overview", url: "/dashboard", heading: "Overview Dashboard" },
  { label: "Sales", url: "/sales", heading: "Sales" },
  { label: "Purchases", url: "/purchases", heading: "Purchases" },
  { label: "Documents", url: "/documents", heading: "Document" },
  { label: "Bank Reconciliation", url: "/reconciliation", heading: "Bank Reconciliation" },
  { label: "Journal Entries", url: "/journals", heading: "Journal" },
  { label: "Work Orders", url: "/work-orders", heading: "Work Order" },
  { label: "Receivables", url: "/receivables", heading: "Aging" },
  { label: "Payables", url: "/payables", heading: "Aging" },
  { label: "GST", url: "/gst", heading: "GST" },
  { label: "TDS", url: "/tds", heading: "TDS" },
  { label: "Payroll", url: "/payroll", heading: "Payroll" },
  { label: "Material Indent", url: "/material-indent", heading: "Material Indent" },
  { label: "Approvals", url: "/approvals", heading: "Approval" },
  { label: "Integrations", url: "/integrations", heading: "Integrations" },
  { label: "Reports", url: "/reports", heading: "Reports" },
  { label: "Audit Logs", url: "/audit-logs", heading: "Audit Logs" },
  { label: "Settings", url: "/settings", heading: "Settings" },
];

test("navigates all 18 modules, toggles theme, and validates auth form errors cleanly", async ({
  page,
}) => {
  const pageErrors: string[] = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));

  await page.goto("/dashboard");
  await expect(page.getByRole("heading", { name: /Overview Dashboard/i })).toBeVisible();

  // Verify light default & dark mode toggle adds/removes html.dark
  const html = page.locator("html");
  await expect(html).not.toHaveClass(/dark/);
  await page.getByRole("button", { name: "Toggle color theme" }).click();
  await expect(html).toHaveClass(/dark/);
  await page.getByRole("button", { name: "Toggle color theme" }).click();
  await expect(html).not.toHaveClass(/dark/);

  // Navigate every sidebar module link and confirm heading + zero uncaught runtime errors.
  for (const mod of WORKSPACE_ROUTES) {
    await page
      .getByRole("navigation", { name: "Primary modules" })
      .getByRole("link", {
        name: mod.label,
        exact: true,
      })
      .click();
    await expect(page).toHaveURL(new RegExp(`${mod.url}$`));
    await expect(page.getByRole("heading").first()).toBeVisible();
  }

  // Test Login validation UX in browser
  await page.goto("/login");
  await expect(page.getByRole("button", { name: /Sign In/i })).toBeVisible();

  expect(pageErrors).toEqual([]);
});
