import { expect, test } from "@playwright/test";
import { readFile } from "node:fs/promises";

test("static subset search and query-string direct details", async ({ page }) => {
  const apiRequests: string[] = [];
  page.on("request", request => { if (/\/v1\//.test(request.url())) apiRequests.push(request.url()); });
  await page.goto("./");
  await expect(page.getByText("Public subset", { exact: true })).toBeVisible();
  await expect(page.getByText("Searches and misses apply to the public extract.")).toBeVisible();
  await page.getByRole("link", { name: "Next page" }).click();
  await expect(page).toHaveURL(/cursor=/);
  const hit = page.locator(".hits a").first();
  await expect(hit).toBeVisible();
  const href = await hit.getAttribute("href");
  const link = new URL(href!, page.url()).href;
  await page.goto(link);
  await expect(page.getByRole("heading", { name: "Normalized allele" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Genomic location" })).toBeVisible();
  expect(apiRequests).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test("public walkthrough exposes no file picker and downloads checked results", async ({ page }) => {
  await page.goto("./annotate/");
  await expect(page.getByRole("heading", { name: "VCF walkthrough" })).toBeVisible();
  await expect(page.locator('input[type="file"]')).toHaveCount(0);
  let [file] = await Promise.all([page.waitForEvent("download"), page.getByRole("link", { name: "Download example VCF" }).click()]);
  expect(await readFile((await file.path())!, "utf8")).toContain("##reference=GRCh38");
  await page.getByRole("button", { name: "Run example" }).click();
  await expect(page.getByRole("heading", { name: "Annotation results" })).toBeVisible();
  await expect(page.locator(".status-counts")).toContainText("REF mismatch");
  [file] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: "Export CSV" }).click()]);
  expect(await readFile((await file.path())!, "utf8")).toContain('"subset"');
  await page.getByRole("link", { name: "Dataset & benchmarks" }).click();
  await expect(page.getByText("Measured on the full local catalog")).toBeVisible();
  await expect(page.getByText("Public extract SHA-256")).toBeVisible();
});
