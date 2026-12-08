import { defineConfig, devices } from "@playwright/test";

const hosted = process.env.PAGES_URL;
const full = process.env.GVAP_FULL_BROWSER === "1";
const prefix = "/genomic-variant-analysis-platform";
const origin = "http://127.0.0.1:3000";
const demo = hosted?.replace(/\/$/, "") || `http://127.0.0.1:4173${prefix}`;
const chrome = process.env.GVAP_SYSTEM_CHROME === "1" ? { channel: "chrome" } : {};
const projects = [
  ...(hosted ? [] : [
    { name: "local-desktop", testMatch: /local.spec.ts/, use: { ...devices["Desktop Chrome"], ...chrome, baseURL: origin } },
    { name: "local-narrow", testMatch: /local.spec.ts/, use: { viewport: { width: 390, height: 844 }, ...chrome, baseURL: origin } },
  ]),
  ...(["desktop", "narrow"] as const).map((mode) => ({
    name: `demo-${mode}`, testMatch: /demo.spec.ts/,
    use: { ...devices["Desktop Chrome"], ...(mode === "narrow" ? { viewport: { width: 390, height: 844 } } : {}),
      ...chrome, baseURL: `${demo}/` },
  })),
];

export default defineConfig({
  testDir: "./e2e", fullyParallel: true,
  // Local projects share an API that accepts one upload at a time.
  workers: hosted ? 2 : 1,
  reporter: process.env.CI ? "github" : "list", retries: process.env.CI ? 1 : 0,
  use: { trace: "retain-on-failure" }, projects,
  webServer: hosted ? undefined : [
    ...(!full ? [{ command: "uv run --locked python scripts/web_fixture.py", cwd: "..",
      url: "http://127.0.0.1:8001/v1/dataset", reuseExistingServer: !process.env.CI, timeout: 90_000 }] : []),
    { command: "npm run dev -- --hostname 127.0.0.1 --port 3000", url: origin, timeout: 90_000,
      env: { NEXT_PUBLIC_GVAP_MODE: "local", NEXT_PUBLIC_BASE_PATH: "", NEXT_PUBLIC_GVAP_API: `http://127.0.0.1:${full ? 8000 : 8001}` },
      reuseExistingServer: false },
    { command: "uv run --locked python scripts/serve_demo.py", cwd: "..", url: `${demo}/`,
      reuseExistingServer: !process.env.CI, timeout: 45_000 },
  ],
});
