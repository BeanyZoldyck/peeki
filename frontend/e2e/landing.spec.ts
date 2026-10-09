import { expect, test } from "@playwright/test";

test("public landing, scroll reveals and private portal link", async ({ page }, testInfo) => {
  const errors: string[] = [];
  const privateRequests: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("request", (request) => {
    if (/\/api\/(session|dashboard|events|camera)/.test(request.url())) privateRequests.push(request.url());
  });
  await page.goto("/");
  await expect(page).toHaveTitle("Peeki — a little eye on things");
  await expect(page.getByRole("heading", { level: 1 })).toContainText("A memory");
  await expect(page.getByRole("link", { name: "Open your Peeki" })).toHaveAttribute("href", "/peeki");
  for (const element of await page.locator("[data-reveal]").all()) {
    await element.scrollIntoViewIfNeeded();
    await expect(element).toHaveClass(/is-visible/);
  }
  for (const [index, scene] of ["watching", "remembering", "thinking"].entries()) {
    await page.locator(`[data-step="${index}"]`).evaluate((element) => element.scrollIntoView({ block: "center" }));
    await expect(page.locator(`.story-pose.active [data-scene="${scene}"]`)).toBeVisible();
  }
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: testInfo.outputPath("landing-desktop.png"), fullPage: true, animations: "disabled" });
  expect(privateRequests).toEqual([]);
  expect(errors).toEqual([]);
  await page.getByRole("link", { name: "Open your Peeki" }).click();
  await expect(page.getByLabel("Portal password")).toBeVisible();
  await page.reload();
  await expect(page.getByLabel("Portal password")).toBeVisible();
  await page.goto("/peeki/");
  await expect(page.getByLabel("Portal password")).toBeVisible();
});

test("email form submits consent, shows success only after persistence", async ({ page }) => {
  await page.route("**/api/waitlist", async (route) => {
    expect(route.request().postDataJSON()).toEqual({ email: "hello@example.com", consent: true, website: "" });
    await route.fulfill({ status: 200, contentType: "application/json", body: '{"ok":true}' });
  });
  await page.goto("/");
  const form = page.getByRole("form", { name: "Join Peeki early access" }).first();
  await form.getByLabel("Email address").fill("hello@example.com");
  await form.getByRole("checkbox").check();
  await form.getByRole("button", { name: "Join early access" }).click();
  await expect(page.getByRole("status").first()).toContainText("You're on the list");
});

test("unavailable signup stays editable and can be retried", async ({ page }) => {
  let attempts = 0;
  await page.route("**/api/waitlist", async (route) => {
    attempts++;
    await route.fulfill({ status: attempts === 1 ? 503 : 200, contentType: "application/json", body: attempts === 1 ? '{"detail":"Unavailable"}' : '{"ok":true}' });
  });
  await page.goto("/");
  const form = page.getByRole("form", { name: "Join Peeki early access" }).first();
  await form.getByLabel("Email address").fill("hello@example.com");
  await form.getByRole("checkbox").check();
  await form.getByRole("button", { name: "Join early access" }).click();
  await expect(form.getByRole("alert")).toContainText("temporarily unavailable");
  await expect(page.getByRole("status")).toHaveCount(0);
  await expect(form.getByLabel("Email address")).toHaveValue("hello@example.com");
  await form.getByRole("button", { name: "Join early access" }).click();
  await expect(page.getByRole("status").first()).toBeVisible();
});

test("mobile layout and reduced motion", async ({ page }, testInfo) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await expect(page.locator(".landing")).not.toHaveClass(/motion-enabled/);
  expect(await page.locator(".hero-bear").evaluate((element) => getComputedStyle(element).animationName)).toBe("none");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  for (const heading of await page.locator("h1, h2, h3").all()) {
    const bounds = await heading.boundingBox();
    expect(bounds!.x).toBeGreaterThanOrEqual(0);
    expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(390);
  }
  await page.screenshot({ path: testInfo.outputPath("landing-mobile.png"), fullPage: true, animations: "disabled" });
  await page.setViewportSize({ width: 320, height: 740 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.locator("#privacy summary").click();
  await expect(page.getByText("We store your email address", { exact: false })).toBeVisible();
});
