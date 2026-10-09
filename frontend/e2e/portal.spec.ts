import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";

// Exercise a local test server; no credentials go into screenshots or source.
const env = readFileSync(new URL("../../.env.local", import.meta.url), "utf8");
const password =
  process.env.PEEKI_TEST_PORTAL_PASSWORD ||
  env.match(/^PEEKI_PORTAL_PASSWORD=(.+)$/m)?.[1];

test("portal login, watches, navigation and responsive layout", async ({
  page,
}, testInfo) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto("/peeki");
  await page.getByLabel("Portal password").fill(password!);
  await page.getByRole("button", { name: "Come on in" }).click();
  await expect(
    page.getByRole("heading", { name: /A little eye/ }),
  ).toBeVisible();
  await expect(page.locator("video")).toHaveCount(0);
  await expect(page.locator(".hero-character .mascot-video")).toBeVisible();
  await page.screenshot({
    path: testInfo.outputPath("peeki-desktop.png"),
    fullPage: true,
    animations: "disabled",
  });
  await page.getByRole("button", { name: "Add a monitor" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page
    .getByLabel("What should Peeki look out for?")
    .fill("Browser test: tell me when a person appears");
  await page.getByRole("button", { name: "Teach Peeki", exact: true }).click();
  await expect(page.getByRole("dialog")).not.toBeVisible();
  await page
    .getByRole("navigation")
    .getByRole("button", { name: /Monitors/ })
    .click();
  await expect(
    page
      .getByRole("heading", {
        name: "Browser test: tell me when a person appears",
        exact: true,
      })
      .first(),
  ).toBeVisible();
  await page.getByRole("switch").first().click();
  await expect(page.getByRole("switch").first()).toHaveAttribute(
    "aria-checked",
    "false",
  );
  await page
    .getByRole("navigation")
    .getByRole("button", { name: "Memories", exact: true })
    .click();
  await expect(
    page.getByRole("button", { name: "Find memories" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Settings & connection" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).not.toBeVisible();
  await page
    .getByRole("navigation")
    .getByRole("button", { name: "Today", exact: true })
    .click();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.screenshot({
    path: testInfo.outputPath("peeki-mobile.png"),
    fullPage: true,
    animations: "disabled",
  });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await page.getByRole("button", { name: "Toggle navigation" }).click();
  await page
    .getByRole("navigation")
    .getByRole("button", { name: "Messages", exact: true })
    .click();
  await expect(
    page.getByRole("textbox", { name: "Message Peeki" }),
  ).toBeVisible();
  expect(errors).toEqual([]);
});
