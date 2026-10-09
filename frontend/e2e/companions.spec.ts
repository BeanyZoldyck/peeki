import { expect, test, type Page } from "@playwright/test";

async function mockPortal(page: Page, enabled = false) {
  const status = {
    device_name: "Living room",
    owner_name: "Your",
    timezone: "America/Detroit",
    connected: true,
    camera_enabled: enabled,
    frame_age_s: null,
    state: enabled ? "watching" : "idle",
    database_connected: true,
    vision_configured: true,
    relay_connected: true,
    revision: 1,
  };
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/events") {
      await route.fulfill({
        contentType: "text/event-stream",
        body: ": keepalive\n\n",
      });
    } else if (path === "/api/session") {
      await route.fulfill({ json: { authenticated: true, configured: true } });
    } else if (path === "/api/dashboard") {
      await route.fulfill({
        json: {
          status,
          watches: [],
          observations: [],
          messages: [],
          notifications: [],
          stats: { memories: 0, watches: 0, notifications: 0 },
        },
      });
    } else if (path === "/api/observations") {
      await route.fulfill({ json: [] });
    } else await route.fulfill({ json: {} });
  });
}

async function navigate(page: Page, name: string) {
  if (
    await page.getByRole("button", { name: "Toggle navigation" }).isVisible()
  ) {
    await page.getByRole("button", { name: "Toggle navigation" }).click();
  }
  await page
    .getByRole("navigation")
    .getByRole("button", { name, exact: true })
    .click();
}

test("transparent companions inhabit each page without changing the camera", async ({
  page,
}, testInfo) => {
  const errors: string[] = [];
  const companionVideos: string[] = [];
  const mascotUrls: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("request", (request) => {
    if (/\.(webm|mp4)(\?|$)/.test(request.url())) {
      companionVideos.push(new URL(request.url()).pathname);
    }
    if (new URL(request.url()).pathname === "/media/mascot.png") {
      mascotUrls.push(request.url());
    }
  });
  await mockPortal(page);
  await page.goto("/peeki");
  await expect(page.locator(".hero-character .mascot-video")).toHaveJSProperty(
    "complete",
    true,
  );
  await page.screenshot({
    path: testInfo.outputPath("peeki-restored-overview.png"),
    fullPage: true,
    animations: "disabled",
  });
  await expect(
    page.locator(".camera-sleeper [data-scene='sleeping']"),
  ).toBeVisible();
  await navigate(page, "Live view");
  await expect(page.getByText("PEEKI’S NAP SPOT")).toBeVisible();
  const sleeper = page.locator(".camera-sleeper img");
  await expect(sleeper).toHaveJSProperty("complete", true);
  await expect(page.locator("video")).toHaveCount(0);
  const stage = await page.locator(".camera-stage").boundingBox();
  const bear = await page.locator(".camera-sleeper").boundingBox();
  expect(bear!.y).toBeLessThan(stage!.y);
  expect(bear!.y + bear!.height).toBeGreaterThan(stage!.y);
  await page.screenshot({
    path: testInfo.outputPath("peeki-sleeping-desktop.png"),
    fullPage: true,
    animations: "disabled",
  });
  await navigate(page, "Memories");
  await expect(
    page.locator(".memory-shelf [data-scene='remembering']"),
  ).toBeVisible();
  await expect(page.locator(".memory-shelf video")).toHaveCount(0);
  await expect(page.locator(".memory-shelf img")).toHaveJSProperty(
    "complete",
    true,
  );
  await page.screenshot({
    path: testInfo.outputPath("peeki-memories-desktop.png"),
    fullPage: true,
    animations: "disabled",
  });
  await navigate(page, "Monitors");
  await expect(
    page.locator(".watch-shelf [data-scene='sleeping']"),
  ).toBeVisible();
  await navigate(page, "Messages");
  await expect(
    page.locator(".chat-still [data-scene='greeting']"),
  ).toBeVisible();
  await page.screenshot({
    path: testInfo.outputPath("peeki-messages-desktop.png"),
    fullPage: true,
    animations: "disabled",
  });
  let finishReply!: () => void;
  const replyReady = new Promise<void>((resolve) => (finishReply = resolve));
  await page.route("**/api/chat", async (route) => {
    await replyReady;
    await route.fulfill({ json: { reply: "A little hello to you, too." } });
  });
  await page
    .getByRole("textbox", { name: "Message Peeki" })
    .fill("Hello Peeki");
  await page.getByRole("button", { name: "Send message" }).click();
  await expect(page.locator(".typing-indicator img")).toHaveAttribute(
    "src",
    "/media/companions/thinking.png?v=stills-20261009-v4",
  );
  finishReply();
  await expect(page.locator(".typing-indicator")).toHaveCount(0);
  await page.getByRole("button", { name: "Settings & connection" }).click();
  await expect(
    page.getByRole("heading", { name: "Peeki’s little setup." }),
  ).toBeVisible();
  await expect(page.locator(".setup-companion")).toHaveCount(0);
  await page.screenshot({
    path: testInfo.outputPath("peeki-setup-desktop.png"),
    fullPage: true,
    animations: "disabled",
  });
  await page.keyboard.press("Escape");
  await page.setViewportSize({ width: 390, height: 844 });
  for (const name of [
    "Today",
    "Live view",
    "Memories",
    "Monitors",
    "Messages",
  ]) {
    await navigate(page, name);
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBe(true);
    if (name === "Live view" || name === "Memories") {
      await page.screenshot({
        path: testInfo.outputPath(`peeki-${name === "Live view" ? "sleeping" : "memories"}-mobile.png`),
        fullPage: true,
        animations: "disabled",
      });
    }
  }
  expect(errors).toEqual([]);
  expect(companionVideos).toEqual([]);
  // The retired artwork must never be requested again; the logo needs a version
  // so browsers and Cloudflare do not serve the old cached mascot.
  expect(mascotUrls.length).toBeGreaterThan(0);
  expect(mascotUrls.every((url) => url.includes("?v="))).toBe(true);
});

test("reduced motion uses transparent stills; awake monitors use the lookout", async ({
  page,
}) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await mockPortal(page, true);
  await page.goto("/peeki");
  await expect(page.locator(".hero-character .mascot-video")).toHaveAttribute(
    "src",
    "/media/companions/original.png?v=stills-20261009-v4",
  );
  await expect(page.locator(".hero-page-companion")).toHaveCount(0);
  await navigate(page, "Monitors");
  await expect(page.locator("[data-scene='watching'] img")).toBeVisible();
  await expect(page.locator(".page-companion video")).toHaveCount(0);
  await navigate(page, "Memories");
  await expect(page.locator("[data-scene='remembering'] img")).toBeVisible();
  await expect(page.locator(".page-companion video")).toHaveCount(0);
});

test("an expired event-stream session returns to login without endless retries", async ({
  page,
}) => {
  await mockPortal(page);
  let sessionRequests = 0;
  let eventRequests = 0;
  await page.route("**/api/session", (route) =>
    route.fulfill({
      json: { authenticated: sessionRequests++ === 0, configured: true },
    }),
  );
  await page.route("**/api/events", (route) => {
    eventRequests++;
    return route.fulfill({
      status: 401,
      json: { detail: "Unlock your Peeki portal first" },
    });
  });
  await page.goto("/peeki");
  await expect(page.locator(".login-card")).toBeVisible();
  await expect(
    page.getByText("Your session expired. Unlock your Peeki portal again."),
  ).toBeVisible();
  expect(eventRequests).toBe(1);
});

test("login keeps the original mascot and layout", async ({ page }, testInfo) => {
  await page.route("**/api/session", (route) =>
    route.fulfill({ json: { authenticated: false, configured: true } }),
  );
  await page.goto("/peeki");
  await expect(page.locator(".login-card .mascot-video")).toHaveAttribute(
    "src",
    "/media/companions/original.png?v=stills-20261009-v4",
  );
  await expect(page.locator(".login-card .mascot-video")).toHaveJSProperty(
    "complete",
    true,
  );
  await expect(page.locator(".login-companion, video")).toHaveCount(0);
  await page.screenshot({
    path: testInfo.outputPath("peeki-restored-login.png"),
    fullPage: true,
    animations: "disabled",
  });
});
