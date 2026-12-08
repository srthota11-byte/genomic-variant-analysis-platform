# Phase 3 release report

Variant Atlas provides a local ClinVar catalog and VCF annotation workflow and a separate public Pages extract. The local full November snapshot and Phase 1 smoke snapshot remain in their original PostgreSQL databases and retain their original release IDs and migration revisions. The Phase 2 panel and measurements are unchanged.

## Implementation

- `web/app/` contains the catalog, release-scoped variant details and accessible locus ruler, upload and walkthrough panels, and dataset and benchmark page. `web/lib/` contains the local and static adapters and spreadsheet-safe CSV export. Package and lock files pin Next.js 16.5.1, React 19.3.1, TypeScript 5.9.3, Tailwind 4.3.5, and Playwright 1.65.2.
- `src/gvap/upload.py` bounds and validates the opt-in loopback VCF endpoint. `api.py` exposes catalog contigs and route configuration, and `matching.py` returns normalized tuples for valid normalized inputs. API runtime verification used Python 3.12.14, FastAPI 0.165.2, Uvicorn 0.56.0, PostgreSQL 17.12, and bcftools 1.25.
- `scripts/generate_demo.py` builds the public records, extracts the Phase 2 summaries, and checks the walkthrough. `scripts/web_fixture.py`, `scripts/serve_demo.py`, and `scripts/measure_upload.py` reproduce the offline browser setup, prefixed static preview and loopback measurements.
- `tests/test_upload.py` and `web/e2e/` exercise the upload contract, migration-backed queries, direct URLs, keyboard use, desktop and narrow rendering, and multiple-hit CSV export. `.github/` runs offline tests and deploys the static export. The README documents native and Compose setup. The Phase 2 reproduction guide now creates `gvap_test`.

## Data and public artifact

The public subset has **268 records and 268 distinct normalized alleles and Variation IDs** on chromosomes 1, 7, 11, 13, 17, 19 and X. It has 237 SNVs, 15 insertions and 16 deletions, with 11 explicit conflict records and 15 records missing a direct germline classification.

- Full source release ID `62fc2f4d7c08c49ee48b00e9a7b923d0391d5765aa7905041d989ec0724d2ea9`.
- Source compressed SHA-256 `0f0f848b8c23c3d994f572c91d84674aec5d8206269aec6605dc09ca88b4a3b4`.
- Reference accession `GCF_000001405.40`, GRCh38.p14.
- Exact subset file SHA-256 `d217ec1f6ca06a064bcca4a55c49a4f9b93311af1ea848aae016a7b343c7df93`. The [selection manifest](../../web/public/demo/manifest.json) names the exact groups, per-group limits and ordering. The repeated selection deduplicates by source ordinal.
- The seven-row public walkthrough uses three matched inputs, one valid miss, one REF mismatch, one unsupported allele and one malformed row. Source hits were checked against the displayed subset. The public site uses the packaged extract and precomputed results. Browsers can download the [example VCF](../../web/public/demo/example.vcf) and its CSV.
- The reviewed publication includes 84 project files covering source, workflows, tests, docs, public fixture and demo assets, and historical reports derived from public ClinVar inputs. The Pages artifact is the static `web/out` tree. Git exclusions cover the reference and source cache, PostgreSQL data, build files, test traces and credentials.
- Attribution and source terms are distinct from the project's software rights notice. [NCBI ClinVar data-use policy](https://www.ncbi.nlm.nih.gov/clinvar/docs/maintenance_use/) · [Software notice](../../LICENSE.md).

## Verification and measurements

All 53 Python tests passed with PostgreSQL integration enabled. The static and synthetic fixture browser suite passed 12 tests. Eight browser tests passed against the real full catalog. Four additional tests passed against the deployed HTTPS site. Chromium runs checked desktop and a 390 px narrow viewport, including keyboard navigation, direct URLs, the VCF walkthrough, and downloads. The tests exercised Phase 1 to Phase 2 migration and a clean upgrade. Type checking, static build, lock verification and npm audit passed. The rendered layout checks reported zero findings.

The Phase 2 238 ms figure remains the warm median for matching 10,000 accepted catalog alleles, measured without upload processing. The separate Phase 3 [loopback upload timing artifact](upload-timings.json) used one warmup and three timed trials per public fixture size.

| Fixture | Bytes | Median HTTP request |
| --- | ---: | ---: |
| Seven-row example | 254 | 9.49 ms |
| 10,000-row repeated example | 250,082 | 295.94 ms |

These Phase 3 timings include request transfer, parsing, database matching, response transfer and client JSON decoding. They exclude startup reference verification, browser rendering and CSV export. The 10,000-row input repeats the seven public example rows in memory and includes both matches and rejected rows. It is a different workload from the Phase 2 matcher test.

## Reproduction

From the repository root, use the [native and Compose directions](../../README.md#phase-3-web-application) to start the test databases and local API. The source paths below refer to public fixtures and benchmark artifacts.

```sh
uv sync --locked
uv lock --check
GVAP_TEST_DATABASE_URL="postgresql+psycopg://$(id -un)@127.0.0.1:55432/gvap_test" uv run --locked pytest -q
GVAP_DATABASE_URL="postgresql+psycopg://$(id -un)@127.0.0.1:55432/gvap_full" uv run --locked python scripts/generate_demo.py
uv run --locked python scripts/measure_upload.py
cd web
npm ci
npm run typecheck
NEXT_TELEMETRY_DISABLED=1 NEXT_PUBLIC_GVAP_MODE=demo NEXT_PUBLIC_BASE_PATH=/genomic-variant-analysis-platform npm run build
npx playwright install chromium
GVAP_BROWSER_DATABASE_URL="postgresql+psycopg://$(id -un)@127.0.0.1:55432/gvap_browser" npm run test:e2e
GVAP_FULL_BROWSER=1 npm run test:e2e -- --project=local-desktop --project=local-narrow
PAGES_URL=https://srthota11-byte.github.io/genomic-variant-analysis-platform/ npm run test:e2e
```

## Public release

- [Public GitHub repository](https://github.com/srthota11-byte/genomic-variant-analysis-platform)
- [HTTPS demo](https://srthota11-byte.github.io/genomic-variant-analysis-platform/)
- [GitHub Actions verification and Pages deploy](https://github.com/srthota11-byte/genomic-variant-analysis-platform/actions/runs/47968495762)
- [Hosted container build and boot](https://github.com/srthota11-byte/genomic-variant-analysis-platform/actions/runs/47968495913)

The Pages smoke fetched the subset over HTTPS and verified the exact local SHA-256. The public flows used static files without API calls. Project paths, direct query-string links, example VCF and generated CSV were exercised against the deployed site. The Pages build is reproducible from the tagged dependency versions and public fixture files.

Docker Engine was unavailable on the Mac. Hosted Docker Compose v2.38.2 built the PostgreSQL-backed CLI, API and web stack, upgraded and seeded a 21-record synthetic snapshot, then booted the API and web containers and verified their loopback HTTP responses. The first hosted check reached both services but its last assertion used ripgrep, which was absent on that runner. The rerun used the available text check and succeeded. Full-catalog container ingestion and opt-in container upload remain unverified. Native opt-in upload and full-catalog searches were exercised end to end.

The software notice adds no software license. ClinVar's separate data-use policy governs source attribution.


## Local upload deadline follow-up

The upload body keeps its 30-second receive deadline. After receipt, processing shares a separate 30-second budget across bcftools, PostgreSQL catalog statements, and cooperative parser and matcher checks. The API returns a fixed HTTP 504 after the worker finishes canceling the timed-out operation and cleaning up. Uploads use a dedicated connection pool. The CLI, offline panel generator, and historical measurements retain their original behavior.

The timeout regressions run a real stalled child process and a PostgreSQL statement that waits. They check process reaping, transaction rollback, scratch cleanup, upload-slot ownership and a successful subsequent upload. Timeout responses, captured app logs and the local PostgreSQL statement log were checked for the synthetic VCF marker.
