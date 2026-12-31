import { expect, test } from "@playwright/test";

// These tests may run with no one watching, so the browser opens only the sites on its list. This asks for one that is
// on no list. When it opens, nothing else runs. See README.md, "The browser's site list".
test("the browser refuses a site that is not on its list", async ({ page }) => {
  const outcome = await page.goto("https://example.com/").then(
    () => "it opened",
    (error: Error) => error.message,
  );
  expect(
    outcome,
    "This browser has no site list, so no other test ran. See e2e/README.md, The browser's site list.",
  ).toMatch(/BY_ADMINISTRATOR/);
});
