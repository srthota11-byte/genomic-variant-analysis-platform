# Variant Atlas

Explore public ClinVar classifications and annotate GRCh38 VCFs against a local, versioned catalog. Search by gene, identifier, or locus, then inspect source classifications, review status, and conflicting reports.

[Open the public demo](https://srthota11-byte.github.io/genomic-variant-analysis-platform/) · [Run the local app](#native-local-app) · [Release report](reports/phase3/release.md)

The public demo uses a 268-record extract and includes a walkthrough with a seven-row example VCF. Search results reflect that extract. The local app can query a full selected ClinVar snapshot and enables VCF annotation only when explicitly configured. Variant Atlas is intended for research and education.

The [initial ingestion report](reports/phase-1.md) covers the versioned PostgreSQL catalog, validation, and scope. See the [software notice](LICENSE.md) and [ClinVar attribution](#data-attribution) for reuse terms.

## Docker Compose setup

Run from the project root with Docker Engine and Docker Compose v2 or later. The PostgreSQL and Python images are pinned by digest. The image build checks the pinned bcftools and uv source or binary archives. The Python project and transitive runtime and test dependencies are pinned in `pyproject.toml` and `uv.lock`.

```sh
export GVAP_DB_PASSWORD="$(openssl rand -hex 24)"
export GVAP_UID="$(id -u)" GVAP_GID="$(id -g)"
mkdir -p .cache/inputs reports
docker compose up -d db
docker compose build cli
docker compose run --rm cli alembic upgrade head
docker compose run --rm cli gvap fetch-verify --report reports/verified-inputs.json
docker compose run --rm cli gvap smoke --report reports/smoke.json
docker compose run --rm cli gvap list
```

Keep the same password across commands for an existing volume. PostgreSQL is reachable from the Compose network. Store a reusable password in an ignored `.env` file if needed. The connection URL expects a URL-safe password such as the hex value above.

## Native setup and tests

The native workflow needs Python 3.12.14, uv 0.12.17, curl, bcftools 1.25 with HTSlib 1.25, and PostgreSQL 17. The report lists the actual versions. Create two separate empty databases for smoke and integration testing. Use a local socket or loopback for development.

```sh
uv sync --locked
export GVAP_DATABASE_URL="postgresql+psycopg://$(id -un)@127.0.0.1:55432/gvap_smoke"
export GVAP_TEST_DATABASE_URL="postgresql+psycopg://$(id -un)@127.0.0.1:55432/gvap_test"
uv run --locked alembic upgrade head
uv run --locked pytest -q
uv run --locked gvap fetch-verify --report reports/verified-inputs.json
uv run --locked gvap smoke --report reports/smoke.json
uv run --locked gvap list
```

For a new native setup, these commands create the two databases used above. Run once with PostgreSQL's binaries on PATH. Homebrew's PostgreSQL 17 binaries are under `$(brew --prefix postgresql@17)/bin`.

```sh
mkdir -p .cache
initdb -D .cache/pg17 --locale=C -E UTF8 --auth=trust --no-instructions
pg_ctl -D .cache/pg17 -l .cache/postgres.log -o "-h 127.0.0.1 -p 55432 -k /tmp" -w start
createdb -h 127.0.0.1 -p 55432 gvap_smoke
createdb -h 127.0.0.1 -p 55432 gvap_test
```

This local test cluster uses trust authentication on the loopback interface. Stop it with `pg_ctl -D .cache/pg17 -m fast stop`.

The integration tests require an empty disposable database, apply the migration, and downgrade after testing. They skip when `GVAP_TEST_DATABASE_URL` is unset. All tests use offline synthetic fixtures. For Compose, create the test database once with `docker compose exec db createdb -U gvap gvap_test`, then run `docker compose run --rm cli pytest -q`.

## Verified inputs and repeatable releases

[inputs.json](inputs.json) pins two dates of the GRCh38 ClinVar archive, the GRCh38.p14 FASTA, the matching assembly report, and their published compressed-file or text MD5 values. `fetch-verify` checks the complete bytes and records SHA-256, byte length, download timestamp and origin. It attempts at most three HTTPS transfers per artifact, with a 15-second connection timeout and a 30-minute per-attempt limit. An interrupted transfer can resume from its ignored partial file. A file with the wrong MD5 produces an artifact-specific error. The independently hashed derived FASTA and index are generated from the verified compressed FASTA. Ingestion checks receipts and recomputes both source and derived digests.

`smoke` activates October and November in sequence, repeats November, rolls back to October, and reactivates November. Use a fresh database to reproduce first-load timings. Both runs scan each entire compressed source and select the first 10,000 physical VCF records on each of chromosomes 1, 17 and X in source order, before eligibility checks. The ordinal is 1-based among all VCF data rows after the header. Per-chromosome counters use assembly-report chromosome labels. The smoke report includes DB fingerprints, source audits, release comparison and actual first-load stage timings.

```sh
uv run --locked gvap ingest october --scope smoke --activate
uv run --locked gvap ingest november --scope smoke
uv run --locked gvap list
uv run --locked gvap activate RELEASE_ID
uv run --locked gvap compare OCTOBER_RELEASE_ID NOVEMBER_RELEASE_ID
uv run --locked gvap rollback
uv run --locked gvap activate NOVEMBER_RELEASE_ID
```

For a future full November import, run `uv run --locked gvap ingest november --scope full --report reports/full-november.json` after verification and migration. The equivalent container command is `docker compose run --rm cli gvap ingest november --scope full --report reports/full-november.json`. Supply `--activate` if the full snapshot should become active. Full scope selects every data row and applies the same allele policy. Plan space for the uncompressed reference, temp staging, table writes, indexes and PostgreSQL WAL. Full-load storage and performance require measurement.

The snapshot ID is a SHA-256 of canonical JSON containing the source digest and date, reference digests and assembly, normalization version, exact bcftools and HTSlib versions, scope and selection. Concurrent same-ID writers serialize via a transaction advisory lock. psycopg streams COPY into a temporary staging table. SQL creates the normalized variants and linked content, validates counts and sets the validation timestamp. Optional activation commits in that same transaction. A failed load rolls back staging, snapshot content and any activation. Run the same command to retry. Reuse returns persisted counts and checks them against the database. Activation accepts validated IDs only. Rollback switches to the previous active ID and keeps the outgoing ID as the next rollback target.

Source-record identity in snapshot comparisons is the exact numeric ClinVar Variation ID field, including its delimiter text when there are several IDs. The fallback for a missing or non-numeric ID is the original allele tuple plus ID text. Content means original tuple and ID, normalized tuple, and all retained raw INFO values. Compare cancels exact duplicate content as a multiset, pairs remaining old and new rows of the same identity as changes, and counts leftover rows as additions or removals. Reordering alone leaves the comparison unchanged. Because the smoke sample is quota based, additions and removals can reflect a row entering or leaving the sample.

## Variant policy and provenance

- The reference is RefSeq GRCh38.p14, accession `GCF_000001405.40`. The FASTA index is checked against the RefSeq accessions and lengths in the assembly report. Accepted contigs are assembled nuclear chromosomes 1–22, X and Y in the Primary Assembly. Sequence name, assigned chromosome, GenBank, RefSeq and UCSC aliases come from the assembly report. Internal contigs use versioned RefSeq accessions.
- The manifest pins the ClinVar source, build and date. Positions use VCF's 1-based coordinates. The entire original REF is checked using `fetch(contig, POS - 1, POS - 1 + len(REF))`, a 0-based, half-open FASTA slice.
- Supported edits are biallelic uppercase A/C/G/T SNVs and pure insertions or deletions of 1–50 edited bases after common prefix and suffix removal. Rejection codes in precedence order are `unsupported_contig`, `multiallelic`, `ambiguous_or_symbolic_allele`, `bad_position`, `ref_mismatch`, `unsupported_edit_type` and `unsupported_edit_size`.
- bcftools norm runs on batches of up to 25,000 with an indexed FASTA and `--check-ref e`. The stable ordinal travels in the temporary VCF ID and rejoins the original record regardless of row ordering or coordinate shifts. There is one normalizer output per input ordinal. The loader checks original and normalized edit equivalence over the local reference interval, then stores the normalized tuple and original tuple. At position 1, edits that need padding at the first base use the following base for deletion or the first base as a right anchor for insertion. For example, if the sequence starts with `CA`, deletion of the first base is `1 CA>A`, and insertion of T before the first base is `1 C>TC`. Repeat left-shifts stop at the chromosome start. Unexpected normalization output aborts the transaction.
- Within a release, many source records can point to one canonical allele. The VCF ID is preserved and projected to `source_identifier` as the Variation ID. `ALLELEID` and `RS` have separate identifier kinds. `GENEINFO` symbol/ID pairs are stored as reported. The raw values of `ALLELEID`, `RS` and `GENEINFO` are also retained. Rows with nonstandard/missing identifier tokens keep their raw strings, and parsed identifier, evidence and gene links require the documented token format.
- `CLNSIG`, `CLNREVSTAT`, `CLNSIGCONF`, `CLNDN`, `CLNDISDB`, `CLNHGVS` and `CLNSIGSCV` are preserved as source strings. `CLNSIGINCL`, `CLNDNINCL` and `CLNDISDBINCL` preserve containing-haplotype or genotype fields by their own names. Oncogenicity and somatic clinical impact retain their separate field families. Missing INFO tags have no annotation row. Explicit source values such as `.`, `not_provided` and `not_specified` retain their text. Source delimiters and header definitions are kept, with no inferred classification-to-condition mapping. SCV links are contributing submission accessions scoped to the relevant aggregation field.
- The report's `database_bytes` is PostgreSQL's whole-database size at each validation point, including other releases already present. Row throughput uses physical rows for scan and accepted rows for normalization, COPY, SQL insert and validation. Database fingerprints hash orderly UTF-8 JSON row streams separately for each release-scoped content table. The source audit checks the first three accepted rows on each chromosome and the first available conflict, germline SCV link and position shift.

## Data attribution

ClinVar is maintained by the National Center for Biotechnology Information, U.S. National Library of Medicine. Cite ClinVar and the versioned inputs when using the data. The VCF contains public summary-level source classifications. This project makes no clinical-validity claim. [ClinVar downloads](https://www.ncbi.nlm.nih.gov/clinvar/docs/downloads/) · [NCBI data-use policy](https://www.ncbi.nlm.nih.gov/clinvar/docs/maintenance_use/) · [GRCh38.p14 assembly](https://www.ncbi.nlm.nih.gov/datasets/genome/GCF_000001405.40/)

## Phase 2 full-scope catalog and API

Use a separate database for the full catalog and benchmarks. The Phase 1 smoke database can stay on its original migration. See [the Phase 2 report](reports/phase2/implementation.md) for measurements, benchmarks and reproduction.

```sh
createdb -h 127.0.0.1 -p 55432 gvap_full
export GVAP_DATABASE_URL="postgresql+psycopg://$(id -un)@127.0.0.1:55432/gvap_full"
uv sync --locked
uv run --locked alembic upgrade 0001_snapshot
env PGOPTIONS="-c work_mem=128MB -c maintenance_work_mem=256MB" \
  uv run --locked gvap ingest november --scope full --activate --report reports/phase2/full-november.json
uv run --locked alembic upgrade head
uv run --locked uvicorn gvap.api:create_app --factory --host 127.0.0.1 --port 8765
```

The HTTP service is read-only. FastAPI serves the OpenAPI schema at `/openapi.json` and interactive documentation at `/docs`.

| Interface | Inputs and output |
| --- | --- |
| `GET /v1/dataset` | Active release ID, source date and scope, assembly, input and reference identities, supported edits and measured counts. |
| `GET /v1/search` | Supply `kind` and `value`. Supported kinds are `gene`, `variation_id`, `allele_id`, `rs` and `coordinate`. For coordinates, use a report-derived contig alias as the value, with a 1-based `start` and optional inclusive `end`. The 1,000,000-base maximum interval tests normalized start position. |
| `GET /v1/records/{record_id}` | The release-scoped `record_id` from a search or match hit is a SHA-256 release ID and original ordinal, separated by a colon. The detail includes source and normalized coordinates, identifiers, genes, source annotations, submission links and provenance. |
| `gvap match ITEMS.json` | Local batch of 1–10,000 structured alleles. Supply `--release-id` to select a validated snapshot and `--report` for JSON output. |

Gene searches compare the exact symbol case-insensitively. Identifier kinds stay in their respective namespaces. The rs query accepts digits with an optional case-insensitive `rs` prefix. Search can filter by `classification` (exact `CLNSIG` string or one exact pipe-delimited token) and `review_status` (exact `CLNREVSTAT` string, including source punctuation). Both predicates apply to the hit's original source record. Direct and included germline fields have separate keys. Missing detail values are JSON null. Source strings and delimiters remain in `source_info`.

Search pages order by original ordinal and accept `limit` from 1 to 100. Pass `next_cursor` as `cursor` with the same search fields and limit. The cursor carries the original release, ordinal and query signature. A newly activated release takes effect for new searches. Existing cursors finish on their original validated release, even after the pointer switches. An explicit `release_id` can also select a validated snapshot. Unknown releases or records return 404. Invalid searches or cursors return 422.

```sh
curl -fsS 'http://127.0.0.1:8765/v1/search?kind=gene&value=BRCA1&limit=5'
curl -fsS 'http://127.0.0.1:8765/v1/search?kind=coordinate&value=chr17&start=43000000&end=43001000'
```

For local matching, supply a JSON array of records with exactly `assembly`, `contig`, `pos`, `ref` and `alt`. The reference receipts are checked once per CLI invocation before using the indexed FASTA. Use the resolved accession (such as `GCF_000001405.40`) or the release's explicit build name. The CLI accepts up to 32 MiB of input.

```json
[
  {"assembly": "GCF_000001405.40", "contig": "chr1", "pos": 66926, "ref": "AG", "alt": "A"},
  {"assembly": "GRCh37", "contig": "chr1", "pos": 66926, "ref": "AG", "alt": "A"}
]
```

```sh
uv run --locked gvap match items.json --report matches.json
```

Each item retains its 1-based input order and returns `matched`, `valid_miss`, `malformed`, `unsupported`, `ref_mismatch`, or `assembly_mismatch`. Validated alleles are normalized in a bounded batch against the pinned FASTA. A match lists every source record at that normalized allele and all its Variation IDs. Python callers can use `gvap.matching.match` with a verified reference and database cursor. This project makes no clinical-validity claim.

## Phase 3 web application

The app is for research and education. The local experience queries the selected PostgreSQL catalog. The public static build uses a verified 268-record ClinVar extract, so public search misses apply only to that extract. See the [Phase 3 release report](reports/phase3/release.md) for verification, artifact identities, benchmark scope and deployment status.

### Native local app

Use Python 3.12, uv, PostgreSQL 17, bcftools 1.25, and Node 22 or later. To create the Phase 2 catalog from scratch, follow the [full import instructions](reports/phase2/reproduction.md). Reuse the database holding your intended active snapshot.

In one terminal from the repository root:

```sh
uv sync --locked
export GVAP_DATABASE_URL="postgresql+psycopg://$(id -un)@127.0.0.1:55432/gvap_full"
uv run --locked alembic upgrade head
export GVAP_APP_ORIGIN=http://127.0.0.1:3000
GVAP_ENABLE_UPLOAD=1 uv run --locked uvicorn gvap.api:create_app \
  --factory --host 127.0.0.1 --port 8000 --no-proxy-headers --no-access-log
```

In a second terminal:

```sh
cd web
npm ci
NEXT_TELEMETRY_DISABLED=1 npm run dev -- --hostname 127.0.0.1 --port 3000
```

Open [the local app](http://127.0.0.1:3000). Omit `GVAP_ENABLE_UPLOAD` to keep annotation disabled. Use the exact displayed origin. `localhost` and `127.0.0.1` are different browser origins.

### Local VCF and CSV

The browser requires explicit GRCh38 selection. The API accepts a raw UTF-8 VCF 4.1 or 4.2 body at `POST /v1/annotate` with `Content-Type: application/vcf` and `X-GVAP-Assembly: GRCh38`. The browser sends the current release as `X-GVAP-Release`. The receiver counts all body bytes, caps uploads at 5 MiB and 10,000 data rows, and admits one upload at a time per API process. Use the eight sites-only columns. Decompress gzip first and convert BCF or remove FORMAT and sample columns with a local tool before upload.

The receiver allows up to 30 seconds to read the body (HTTP 408 on expiry). After receiving the complete body, the API starts a separate 30-second monotonic processing deadline. Parsing and matching check the remaining budget. The native normalizer is killed and reaped if it exceeds the remaining time. Each PostgreSQL catalog statement uses a transaction-local statement timeout set from that same budget. A processing expiry returns a fixed HTTP 504 message after rollback and scratch cleanup as needed. The upload slot stays occupied through cleanup, including if the caller disconnects. Process launch, connection failures, cleanup and response serialization may add to the elapsed response time. CLI ingestion and benchmark commands retain their existing timeout behavior.

PostgreSQL omits bind parameters from upload transaction errors. Keep custom SQL, bind, or packet tracing disabled on the local annotation connection to avoid recording data outside the app's logging controls.

The parser accepts GRCh38, hg38, GRCh38.p14, RefSeq GCF_000001405.40 and GenBank GCA_000001405.29 declarations. It rejects recognized contradictory builds in reference or contig assembly metadata, older versions of a supported nuclear RefSeq accession, and inconsistent lengths for supported contigs. Unknown or absent metadata is treated as undeclared. The user selection and original REF check still apply. The load path reads metadata as text and makes no outbound requests. Temporary matcher files are scoped to one request. Access logging is disabled for the documented server, and annotation content stays out of the database, browser storage, telemetry and URLs.

The browser keeps results in memory until the annotation page is left or reloaded. Export uses one row per input hit with a hit index and a JSON array of Variation IDs. Inputs without hits produce one row. Formula-like cells are escaped for spreadsheets. The export records the release and assembly. Treat any exported file as local user data.

### Docker Compose and offline verification

The API and web ports bind to host loopback only. Use Compose default upload-off mode for catalog work. The optional container bridge setting lets the API receive loopback-published traffic through Docker NAT while requiring the configured browser origin and loopback Host.

```sh
export GVAP_DB_PASSWORD="$(openssl rand -hex 24)"
export GVAP_UID="$(id -u)" GVAP_GID="$(id -g)"
mkdir -p .cache/inputs reports
docker compose up -d db
docker compose run --rm cli alembic upgrade head
docker compose run --rm cli gvap fetch-verify
docker compose run --rm cli gvap ingest november --scope full --activate
GVAP_ENABLE_UPLOAD=1 docker compose up --build -d api web
docker compose exec db createdb -U gvap gvap_test
docker compose run --rm cli pytest -q
```

For native browser tests, create a dedicated empty `gvap_browser` database. Because the fixture plants a synthetic release, point `GVAP_BROWSER_DATABASE_URL` only to this disposable database. The fixture applies the Phase 1 schema, seeds a synthetic release, then upgrades to Phase 2. Normal CI uses the checked public subset, the compact synthetic FASTA and a fresh PostgreSQL service.

```sh
createdb -h 127.0.0.1 -p 55432 gvap_browser
export GVAP_BROWSER_DATABASE_URL="postgresql+psycopg://$(id -un)@127.0.0.1:55432/gvap_browser"
cd web
npm ci
npm run typecheck
NEXT_TELEMETRY_DISABLED=1 NEXT_PUBLIC_GVAP_MODE=demo \
  NEXT_PUBLIC_BASE_PATH=/genomic-variant-analysis-platform npm run build
npx playwright install chromium
npm run test:e2e
```

For Publish mode run `npm run build` with the same public settings. The output is `web/out`, with a static `variant/` route for query-string direct details. Verify locally using `uv run --locked python scripts/serve_demo.py`. Set `PAGES_URL` to run only the demo tests against the deployed site. Recreate the public extract using `uv run --locked python scripts/generate_demo.py` with the pinned full release available. The [software notice](LICENSE.md) and [NCBI ClinVar data-use policy](https://www.ncbi.nlm.nih.gov/clinvar/docs/maintenance_use/) apply separately.
