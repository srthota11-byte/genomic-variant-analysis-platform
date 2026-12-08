# Phase 1 implementation report

Phase 1 implements verified acquisition, reference validation, offline allele normalization, PostgreSQL snapshot loads, active-release switching, and reproducible CLI smoke reports. The real imports used a native loopback-only PostgreSQL cluster. Docker Compose configuration was validated separately.

## Changed files

- `inputs.json` pins the source and reference artifacts. `src/gvap/inputs.py` manages verified and derived caches.
- `src/gvap/variants.py` validates reference metadata, streams source rows and normalizes supported edits. `src/gvap/database.py` handles COPY, snapshot integrity, activation and comparison. `src/gvap/cli.py` and `src/gvap/audit.py` provide command entry points, release fingerprints and direct audits.
- `alembic.ini`, `migrations/env.py` and `migrations/versions/0001_snapshot.py` provide the PostgreSQL schema and reversible migration.
- `pyproject.toml`, `uv.lock`, `.python-version`, `Dockerfile` and `compose.yaml` define the environment. Ignore files exclude genomic inputs, reference indexes, local databases, credentials and scratch files.
- `tests/` covers offline source parsing, normalization, verified input handling and PostgreSQL integration. `README.md` documents operation and data policy.

## Reproduction commands

This native sequence starts with empty `gvap_smoke` and `gvap_test` databases in a PostgreSQL instance on port 55432. The container commands and the full import command are in [the README](../README.md).

```sh
uv sync --locked
uv lock --check
export GVAP_DATABASE_URL="postgresql+psycopg://$(id -un)@127.0.0.1:55432/gvap_smoke"
export GVAP_TEST_DATABASE_URL="postgresql+psycopg://$(id -un)@127.0.0.1:55432/gvap_test"
uv run --locked alembic upgrade head
uv run --locked pytest -q
uv run --locked gvap fetch-verify --report reports/verified-inputs.json
uv run --locked gvap smoke --report reports/smoke.json
uv run --locked gvap list
```

## Tested tools

Python 3.12.14, PostgreSQL 17.12 (Homebrew), SQLAlchemy 2.0.48, Alembic 1.18.4, psycopg and psycopg-binary 3.3.3 with libpq 18.0, pysam 0.23.3 with bundled HTSlib 1.21, bcftools 1.25 with HTSlib 1.25, pytest 9.0.2, uv 0.12.17, curl 8.7.1 and Docker Compose 5.8.1 (configuration only). Native platform was macOS arm64.

## Verified source digests

| Artifact | Bytes | MD5 | SHA-256 |
| --- | ---: | --- | --- |
| `clinvar_20261004.vcf.gz` | 200,145,964 | `c665dba2aa11f745fc38a6973af8025e` | `4bff32d11c1757330d39b27605a6b2cbf0a81aa1213221f93988357064413581` |
| `clinvar_20261101.vcf.gz` | 201,346,922 | `d10e4ce308dc3f9dc10b94d3027b00f1` | `0f0f848b8c23c3d994f572c91d84674aec5d8206269aec6605dc09ca88b4a3b4` |
| `GCF_000001405.40_GRCh38.p14_genomic.fna.gz` | 972,898,531 | `c30471567037b2b2389d43c908c653e1` | `11912a45a545bf01a10b2a7f10eb7a42924436b4d19b476b1899834fb7ba74a3` |
| `GCF_000001405.40_GRCh38.p14_assembly_report.txt` | 79,172 | `397f7f7c9f6b8c06600a74f7deb2e67f` | `04e40091e427dae4f0c7dcc1b67792b8d4d5413903ea6b1d171840664e2da989` |

All four computed MD5 values matched the manifest. The verification receipts include provenance and download timestamps. The smoke report preserves both file headers and separate SHA-256 values for the derived FASTA and its index. The FASTA index matched the RefSeq assembly report.

The published values were checked against the NCBI checksum files. [October MD5](https://ftp.ncbi.nlm.nih.gov/pub/clinvar/vcf_GRCh38/archive_2.0/2026/clinvar_20261004.vcf.gz.md5) · [November MD5](https://ftp.ncbi.nlm.nih.gov/pub/clinvar/vcf_GRCh38/archive_2.0/2026/clinvar_20261101.vcf.gz.md5) · [Reference MD5 list](https://ftp.ncbi.nlm.nih.gov/genomes/all/GCF/000/001/405/GCF_000001405.40_GRCh38.p14/md5checksums.txt)

## Synthetic verification

The suite passed 33 tests with PostgreSQL enabled. The integration tests applied and downgraded the migration on a disposable database. They verified release-membership foreign keys, coalescing source records without losing their IDs, a real same-identity advisory-lock wait, rollback, reactivation and a clean retry after injected validation failure. The injected failure occurred after staged rows reached snapshot tables and before activation. The previous snapshot fingerprint and pointer were unchanged when the transaction rolled back. The synthetic refresh had one addition, one removal and one annotation change. Without a database URL, 31 tests passed and two PostgreSQL tests skipped. Default fixtures require no NCBI connection.

## Real smoke

| Source | Physical rows scanned | Selected | Accepted | Rejected | Distinct alleles | Distinct Variation IDs | Database bytes at validation | First import |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| October | 4,588,517 | 30,000 | 29,875 | 125 | 29,875 | 29,875 | 140,244,659 | 39.57 s |
| November | 4,616,247 | 30,000 | 29,874 | 126 | 29,874 | 29,874 | 294,377,139 | 22.05 s |

Each source contributed exactly 10,000 selected records per chromosome on 1, 17 and X. Selected counts reconcile to accepted and rejected records overall and for every chromosome.

| Source | Verify inputs and reference | Scan and prefilter | Normalize | Revalidate and COPY | Set-based inserts | DB validation |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| October | 31.84 s | 3.73 s | 0.05 s | 0.20 s | 3.69 s | 0.03 s |
| November | 9.54 s | 3.74 s | 0.06 s | 0.19 s | 8.39 s | 0.10 s |

- October rejection totals were `ambiguous_or_symbolic_allele` 8, `unsupported_edit_size` 41, `unsupported_edit_type` 76. The database had 702 selected accepted rows with explicit germline conflict detail and 33,531 contributing germline SCV links.
  The direct source audit checked conflict `Uncertain_significance_(1)|Likely_benign_(2)` on Variation ID `1043045`.
  The direct source audit checked contributing SCV `SCV005419006` on Variation ID `3385321`.
  The audit checked 10 original and normalized tuples against the corresponding source rows and the FASTA.
- November rejection totals were `ambiguous_or_symbolic_allele` 8, `unsupported_edit_size` 41, `unsupported_edit_type` 77. The database had 702 selected accepted rows with explicit germline conflict detail and 33,549 contributing germline SCV links.
  The direct source audit checked conflict `Uncertain_significance_(1)|Likely_benign_(2)` on Variation ID `1043045`.
  The direct source audit checked contributing SCV `SCV005419006` on Variation ID `3385321`.
  The audit checked 10 original and normalized tuples against the corresponding source rows and the FASTA.

The comparison recorded **109 additions, 110 removals, 144 changed records and 29,621 unchanged records**. The totals reconcile with both accepted row counts. The comparison is limited to the quota-based smoke snapshots. A record can be added to or removed from the selection when it crosses a quota boundary.

### Active release evidence

- October initial ID `fb37119fa2eb6a92e1ff3efb68ce03456f14c7274d9ee0283cfcb7eb5d71d01c`.
- November switched to `d40cf6755f530db1a63feeb404650eaffa37d90d60231689c805bf0f78063380`.
- November rerun took 9.05 s and reused the same release. All six release-content tables had identical row counts and SHA-256 fingerprints, and the pointer timestamp was unchanged.
- Rollback returned October with its original content fingerprints. Reactivation returned November with its original content fingerprints.

See [the smoke report](smoke.json) and [source verification receipts](verified-inputs.json) for per-chromosome counts, stage throughput, source audit rows and detailed activation fingerprints.

## Full-scale results and limitations

Full-catalog ingestion was optional and was not run. The physical scan counts above come from the full source scan used to select smoke rows. They do not establish full-catalog acceptance, storage or throughput. To run the full November import after migration and verification:

```sh
uv run --locked gvap ingest november --scope full --report reports/full-november.json
```

Docker Compose 5.8.1 accepted the configuration. Docker Engine was unavailable on this host, so the image build and container execution remain unverified. The import, migrations and tests ran against local PostgreSQL and the pinned native bcftools. Synthetic and archived real inputs are kept in separate databases. No clinical-validity claim is made.
