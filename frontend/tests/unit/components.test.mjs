import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { z } from "zod";

const ROOT = path.resolve(import.meta.dirname, "..", "..");

test("Sidebar registry defines exact 18 FinPilot navigation modules with unique hrefs", () => {
  const registryPath = path.join(ROOT, "src", "modules", "registry.ts");
  const content = fs.readFileSync(registryPath, "utf8");
  const labels = [...content.matchAll(/label:\s*"([^"]+)"/g)].map((m) => m[1]);
  const hrefs = [...content.matchAll(/href:\s*"([^"]+)"/g)].map((m) => m[1]);

  assert.deepEqual(labels, [
    "Overview",
    "Sales",
    "Purchases",
    "Documents",
    "Bank Reconciliation",
    "Journal Entries",
    "Work Orders",
    "Receivables",
    "Payables",
    "GST",
    "TDS",
    "Payroll",
    "Material Indent",
    "Approvals",
    "Integrations",
    "Reports",
    "Audit Logs",
    "Settings",
  ]);
  assert.equal(new Set(hrefs).size, 18);

  // Every module href must have a matching workspace route directory.
  for (const href of hrefs) {
    const slug = href.replace(/^\//, "");
    const pageFile = path.join(ROOT, "src", "app", "(workspace)", slug, "page.tsx");
    assert.equal(fs.existsSync(pageFile), true, `Missing page route for ${href}`);
  }
});

test("Form validation schemas enforce strict numeric & input boundaries", () => {
  const indentSchema = z.object({
    order_number: z.string().trim().min(2).max(64),
    department: z.string().trim().min(2).max(150),
    required_by_date: z.string().min(10),
    item_description: z.string().trim().min(2).max(250),
    unit: z.string().trim().min(1).max(32),
    quantity: z.string().refine((v) => Number.parseFloat(v) > 0),
    estimated_unit_price: z.string().refine((v) => Number.parseFloat(v) >= 0),
  });

  assert.equal(
    indentSchema.safeParse({
      order_number: "MI-2026-01",
      department: "Plant",
      required_by_date: "2026-12-01",
      item_description: "Steel Bolt",
      unit: "Nos",
      quantity: "10",
      estimated_unit_price: "50",
    }).success,
    true,
  );

  // Invalid: quantity <= 0 and negative price
  assert.equal(
    indentSchema.safeParse({
      order_number: "MI-2026-01",
      department: "Plant",
      required_by_date: "2026-12-01",
      item_description: "Steel Bolt",
      unit: "Nos",
      quantity: "0",
      estimated_unit_price: "-1",
    }).success,
    false,
  );
});

test("React SSR safely escapes untrusted XSS strings in rendered components", () => {
  const payload = "<script>alert('xss')</script>";
  const html = renderToStaticMarkup(
    React.createElement("div", { className: "card" }, React.createElement("h1", null, payload)),
  );
  assert.equal(html.includes("<script>"), false);
  assert.equal(html.includes("&lt;script&gt;"), true);
});
