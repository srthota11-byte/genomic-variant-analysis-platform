import { expect, test } from "@playwright/test";
import { readFile } from "node:fs/promises";
import { makeCsv } from "../lib/csv";
import type { AnnotationResult } from "../lib/catalog";

const full = process.env.GVAP_FULL_BROWSER === "1";

test("keyboard search, germline filter, pagination, and direct variant locus", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("Local workspace")).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused();
  await page.getByLabel("Classification").selectOption("Benign");
  const searchButton = page.getByRole("button", { name: "Search catalog" });
  await searchButton.focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/classification=Benign/);
  const first = page.locator(".hits a").first();
  const idBefore = await first.getAttribute("href");
  await page.getByRole("link", { name: "Next page" }).click();
  await expect(page).toHaveURL(/cursor=/);
  await expect(first).toBeVisible();
  await expect(first).not.toHaveAttribute("href", idBefore!);
  await first.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "Original allele" })).toBeVisible();
  const detail = page.url();
  await page.reload();
  await expect(page).toHaveURL(detail);
  await expect(page.getByRole("heading", { name: "Genomic location" })).toBeVisible();
  const range = page.getByText(/^Window .*inclusive/);
  const before = await range.innerText();
  const zoom = page.getByRole("button", { name: "Zoom in" });
  await zoom.focus();
  await page.keyboard.press("Enter");
  await expect(range).not.toHaveText(before);
  await page.getByRole("link", { name: "Search this interval" }).click();
  await expect(page.getByLabel("Start position")).toHaveValue(/\d+/);
  await expect(page.locator(".hits a").first()).toBeVisible();
});

test("separate loading, empty results, invalid input and API failure", async ({ page }) => {
  let open!: () => void;
  const gate = new Promise<void>(resolve => { open = resolve; });
  await page.route("**/v1/search?**", async (route) => {
    if (route.request().url().includes("value=VOID")) {
      await route.fulfill({ json: { release_id: "empty", hits: [], next_cursor: null } });
    } else if (route.request().url().includes("value=OUTAGE")) {
      await route.fulfill({ status: 503, json: { detail: "Temporary catalog outage" } });
    } else {
      await gate;
      await route.continue();
    }
  });
  await page.goto("/");
  await expect(page.getByText("Loading catalog records…")).toBeVisible();
  open();
  await expect(page.locator(".hits a").first()).toBeVisible();
  await page.getByLabel("Gene symbol", { exact: true }).fill("VOID");
  await page.getByRole("button", { name: "Search catalog" }).click();
  await expect(page.getByText("No matching records")).toBeVisible();
  await page.getByLabel("Gene symbol", { exact: true }).fill("OUTAGE");
  await page.getByRole("button", { name: "Search catalog" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "Temporary catalog outage" })).toBeVisible();
  await page.getByLabel("Search by").selectOption("allele_id");
  await page.getByLabel("Allele ID", { exact: true }).fill("rsOops");
  await page.getByRole("button", { name: "Search catalog" }).click();
  await expect(page.getByText("Enter a numeric identifier", { exact: false })).toBeVisible();
});

test("VCF upload, distinct statuses, linked evidence and safe CSV download", async ({ page }) => {
  const header = "##fileformat=VCFv4.2\n##reference=GRCh38\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n";
  const fixture = Buffer.from(header + [
    "1\t3\t=1+1\tA\tAA\t.\t.\t.", "1\t8\t.\tT\tC\t.\t.\t.",
    "1\t5\t.\tC\tT\t.\t.\t.", "1\t5\t.\tA\t<DEL>\t.\t.\t.", "invalid",
  ].join("\n") + "\n");
  const input = full ? await readFile("public/demo/example.vcf") : fixture;
  await page.goto("/annotate/");
  await page.getByLabel("Input assembly").selectOption("GRCh38");
  await page.getByLabel("Sites-only VCF file").setInputFiles({ name: "example.vcf", mimeType: "application/vcf", buffer: input });
  const annotate = page.getByRole("button", { name: "Annotate VCF" });
  await expect(annotate).toBeEnabled();
  await annotate.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "Annotation results" })).toBeVisible();
  for (const state of ["Matched", "Valid miss", "Unsupported", "Malformed row", "REF mismatch"])
    await expect(page.locator(".status-counts")).toContainText(state);
  const matches = page.locator(".annotated-list li").first().getByRole("link");
  await expect(matches).toHaveCount(full ? 1 : 2);
  const [file] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: "Export CSV" }).click()]);
  const csv = await readFile((await file.path())!, "utf8");
  expect(csv).toContain("normalized_contig");
  expect(csv).toContain("ref_mismatch");
  if (!full) {
    expect(csv).toContain("\"'=1+1\"");
    expect(csv).toContain('[""101""]');
    expect(csv).toContain('[""102""]');
  }
  expect(page.url()).not.toContain("example.vcf");
  await matches.first().click();
  await expect(page.getByRole("heading", { name: "Contributing germline submissions" })).toBeVisible();
});

test("CSV escaping also neutralizes control, Unicode and whitespace formula prefixes", () => {
  const payload = { release_id: "release", scope: "test", assembly_accession: "assembly", source_date: "date",
    results: [{ item: 1, status: "malformed", reason: null, matches: [],
      original: { source_line: 2, contig: " =1+1", pos: "\tcommand", ref: "＋1", alt: "A", vcf_id: 'a"b' } }],
  } satisfies AnnotationResult;
  const csv = makeCsv(payload);
  for (const value of ["' =1+1", "'\tcommand", "'＋1", 'a""b']) expect(csv).toContain(value);
});
