import { expect, test, type Page } from "@playwright/test";

import { E2E_PASSWORD, activateWithToken } from "./helpers/welcome";

// itc-034 (DEC-SCOPE-444; IW1) -- an IT counselor records a walk-in as a lead from My leads, on csc-004's terms in the IT team: source
// preset to Walk-in, no Division picker, only IT products, the lead opens as the counselor's, a repeat mobile shows the duplicate panel.
// Throwaway IT counselor; requires the stack running with `python -m app.seed` applied (IT products from migration 0076).
test.describe.configure({ timeout: 180_000 });

async function signIn(page: Page, portal: "it" | "admin", email: string, password: string, landing: string) {
  await page.context().clearCookies();
  await page.goto(`/${portal}/login`);
  await page.fill("#login-email", email);
  await page.fill("#login-password", password);
  await page.click("button:has-text('Sign in securely')");
  await page.waitForURL(`**${landing}`);
}

async function freshItCounselor(page: Page): Promise<void> {
  const stamp = Date.now();
  await signIn(page, "admin", "superadmin@edusphere.local", "Demo@123", "/admin");
  const response = await page.request.post("/api/v1/admin/users", {
    data: { role: "counselor", division: "it", full_name: `E2E IW Counselor ${stamp}`, email: `itc034-c-${stamp}@example.local` },
  });
  expect(response.status(), await response.text()).toBe(201);
  const counselor = await response.json();
  await page.request.post("/api/v1/auth/logout");
  await activateWithToken(page.request, counselor.development_welcome_token);
  await signIn(page, "it", counselor.email, E2E_PASSWORD, "/it/counselor/dashboard");
}

const mobile = () => `8${String(Date.now()).slice(-9)}`;

async function openNewWalkInLead(page: Page) {
  await page.goto("/it/counselor/leads");
  await page.getByRole("link", { name: "New walk-in lead" }).click();
  await expect(page.getByRole("heading", { name: "New walk-in lead" })).toBeVisible();
  await expect(page.getByText("a telecaller from the IT team is also assigned")).toBeVisible();
}

async function fill(page: Page, name: string, phone: string) {
  await page.getByLabel(/Student name/).fill(name);
  await page.getByLabel(/Mobile number/).fill(phone);
  const product = page.getByLabel(/Product interest/);
  await expect(product.locator("option").nth(1)).toBeAttached();
  await product.selectOption({ index: 1 });
}

test("an IT counselor records a walk-in lead that opens as theirs, and a repeat is caught as a duplicate (itc-034)", async ({ page }) => {
  const consoleErrors: string[] = [];
  page.on("console", (m) => m.type() === "error" && !m.text().includes("status of 409") && consoleErrors.push(m.text()));
  page.on("pageerror", (e) => consoleErrors.push(e.message));
  await freshItCounselor(page);
  await openNewWalkInLead(page);
  await expect(page.getByLabel(/Lead source/)).toHaveValue("walk_in");
  await expect(page.getByLabel(/Division/)).toHaveCount(0);
  const products = (await (await page.request.get("/api/v1/telecaller/products?active=true&limit=100")).json()).items as { id: string; team: string | null }[];
  const offered = await page.getByLabel(/Product interest/).locator("option").evaluateAll((os) => os.map((o) => (o as HTMLOptionElement).value).filter(Boolean));
  expect(offered.length).toBeGreaterThan(0);
  for (const id of offered) expect([null, "it"]).toContain(products.find((p) => p.id === id)?.team ?? null);

  const phone = mobile();
  const name = `IT Walk-in ${Date.now()}`;
  await fill(page, name, phone);
  await page.getByRole("button", { name: "Create lead" }).click();
  await page.waitForURL(/\/it\/counselor\/leads\/[0-9a-f-]{36}$/);
  await expect(page.getByText(name).first()).toBeVisible();

  await page.goto("/it/counselor/leads");
  await expect(page.getByRole("row").filter({ hasText: name })).toBeVisible();

  await openNewWalkInLead(page);
  await fill(page, "Same Person Again", phone);
  await page.getByRole("button", { name: "Create lead" }).click();
  await expect(page.getByRole("heading", { name: /Lead already exists/ })).toBeVisible();
  await expect(page.getByRole("link", { name: /^Open LD-/ })).toBeVisible();
  expect(consoleErrors).toEqual([]);
});

test("the IT walk-in form fits a phone screen (itc-034)", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await freshItCounselor(page);
  await openNewWalkInLead(page);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
});
