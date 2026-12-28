import { expect, test } from "@playwright/test";
import { ACCOUNTS, login } from "./helpers";

test("a wrong password is refused with a Hebrew message", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("מייל").fill(ACCOUNTS.volunteer.email);
  await page.getByLabel("סיסמה").fill("definitely-wrong-password");
  await page.getByRole("button", { name: "כניסה" }).click();
  await expect(page.getByText("מייל או סיסמה שגויים")).toBeVisible();
  await expect(page).toHaveURL(/\/login$/);
});

test("a volunteer signs in and reaches the home screen", async ({ page }) => {
  await login(page, ACCOUNTS.volunteer);
  await expect(page.getByText(/^שלום,/)).toBeVisible();
});

test("זכור אותי is on by default and keeps the session after the browser closes", async ({ page, context }) => {
  await page.goto("/login");
  const remember = page.getByRole("checkbox", { name: "זכור אותי" });
  await expect(remember).toBeChecked();
  await page.getByLabel("מייל").fill(ACCOUNTS.volunteer.email);
  await page.getByLabel("סיסמה").fill(ACCOUNTS.volunteer.password);
  await page.getByRole("button", { name: "כניסה" }).click();
  await expect(page.getByText(/^שלום,/)).toBeVisible();
  const cookie = (await context.cookies()).find((c) => c.name === "mda_session");
  expect(cookie).toBeDefined();
  // A persistent cookie (expires in the future, about 30 days), not a browser-session cookie.
  expect(cookie!.expires).toBeGreaterThan(Date.now() / 1000 + 29 * 24 * 3600);
});

test("without זכור אותי the session cookie is a browser-session cookie", async ({ page, context }) => {
  await page.goto("/login");
  await page.getByRole("checkbox", { name: "זכור אותי" }).uncheck();
  await page.getByLabel("מייל").fill(ACCOUNTS.volunteer.email);
  await page.getByLabel("סיסמה").fill(ACCOUNTS.volunteer.password);
  await page.getByRole("button", { name: "כניסה" }).click();
  await expect(page.getByText(/^שלום,/)).toBeVisible();
  const cookie = (await context.cookies()).find((c) => c.name === "mda_session");
  expect(cookie).toBeDefined();
  expect(cookie!.expires).toBe(-1); // no Max-Age: the browser forgets it when it closes
});

test("the phone layout has no horizontal scrolling on the home screen", async ({ page }) => {
  await login(page, ACCOUNTS.volunteer);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(overflow).toBeLessThanOrEqual(0);
});
