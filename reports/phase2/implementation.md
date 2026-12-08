# Phase 2 implementation report

The complete November ClinVar source was imported into a separate PostgreSQL database. Search, detail, metadata and local matching are implemented. The fixed query workload ran against the same full snapshot before and after the search-index migration.

## Implementation and reproduction

- `src/gvap/catalog.py` and `api.py` add release-scoped search and detail, metadata, source-level filters and cursor pagination.
- `src/gvap/matching.py` and the CLI add ordered, structured local matching with original REF checks, batch normalization and all matching records.
- `src/gvap/database.py` handles nonconforming GENEINFO tokens without losing their raw annotation. `audit.py` adds full-scope sampling, and `migrations/versions/0002_search_indexes.py` adds reversible B-tree paths.
- `scripts/` contains the independent panel freezer, scorer, full-run verification, benchmark and report generator. `benchmarks/` holds the versioned frozen labels. `tests/test_phase2.py` exercises the API and matching service.
- `pyproject.toml` and `uv.lock` pin the API and benchmark dependencies. The Docker build context includes the frozen files needed by offline tests.

The exact setup, ingestion, API, score, benchmark and downgrade commands are in [reproduction.md](reproduction.md). Endpoint definitions and examples are in the [README](../../README.md).

## Environment

Python 3.12.14, PostgreSQL 17.12 (Homebrew), SQLAlchemy 2.0.48, Alembic 1.18.4, psycopg 3.3.3, pysam 0.23.3 with HTSlib 1.21, bcftools 1.25 with HTSlib 1.25, uv 0.12.17, pytest 9.0.2, fastapi 0.165.2, uvicorn 0.56.0, httpx 0.29.0.

Native hardware and OS were Mac16,12, 10, 17179869184 (model, logical CPU count, RAM bytes) on macOS-26.6.2-arm64-arm-64bit. PostgreSQL settings and per-relation and per-index sizes appear in both latency JSON files. Import session settings were `work_mem=128MB` and `maintenance_work_mem=256MB`.

## Full November import

Release ID `62fc2f4d7c08c49ee48b00e9a7b923d0391d5765aa7905041d989ec0724d2ea9`. Assembly `GCF_000001405.40`. Scope `full`.

| Verified object | MD5 | SHA-256 |
| --- | --- | --- |
| clinvar_20261101.vcf.gz | `d10e4ce308dc3f9dc10b94d3027b00f1` | `0f0f848b8c23c3d994f572c91d84674aec5d8206269aec6605dc09ca88b4a3b4` |
| GCF_000001405.40_GRCh38.p14_genomic.fna.gz | `c30471567037b2b2389d43c908c653e1` | `11912a45a545bf01a10b2a7f10eb7a42924436b4d19b476b1899834fb7ba74a3` |
| GCF_000001405.40_GRCh38.p14_assembly_report.txt | `397f7f7c9f6b8c06600a74f7deb2e67f` | `04e40091e427dae4f0c7dcc1b67792b8d4d5413903ea6b1d171840664e2da989` |
| Derived fai | `19cd351cdb117a2198689cc8648769f0` | `0afdd6ac2a873585725622de2310a55a5f6065b623a093467e7e26c66ba61de7` |
| Derived fasta | `689762f267eafe361b6ee4b21638eb51` | `df6e4918316e05a9cc1fd29c352841d3678b607d7a436819cd43371b52c814c0` |

Scanned and selected **4,616,247** records. Accepted **4,583,040** and rejected **33,207**, reconciling for every chromosome. The snapshot has **4,583,040** normalized alleles, **4,583,040** Variation IDs, 182,931 explicit germline-conflict rows and 6,346,129 contributing germline SCV links.

Rejected totals were `ambiguous_or_symbolic_allele` 2,007, `unsupported_contig` 3,187, `unsupported_edit_size` 5,465, `unsupported_edit_type` 22,548. The per-chromosome counters and reason breakdowns are in [full-november.json](full-november.json).

End-to-end ingestion took **1,155.76 s** (3,994 scanned rows/s end to end).

| Stage | Seconds | Rows/s |
| --- | ---: | ---: |
| verify_inputs_and_reference | 8.05 | — |
| scan_and_prefilter | 14.91 | 309,586 |
| normalization | 7.99 | 573,782 |
| revalidation_and_copy | 33.11 | 138,439 |
| database_insert | 1,062.26 | 4,314 |
| database_validation | 28.77 | 159,315 |

PostgreSQL reported 20,365.5 MiB at validation inside the transaction, which still held staging. The prepared baseline database occupied 18,088.0 MiB after commit.

The 13.55 s same-input rerun reused the release, verified the database totals and preserved the active pointer and all six sample content fingerprints. The audit sampled 74 original source rows and normalized tuples, including SNV, deletion, insertion, a germline conflict and contributing SCV. The whole-release check counted 0 source records with changes to position, REF or ALT during normalization. The independent panel separately tests shifted queries. [Full audit and rerun evidence](full-verification.json).

The first **full-scope** attempt rolled back after 618.78 s at gene insertion. An invalid GENEINFO token produced a null pair through the scalar SQL expression. The corrected set-returning expression preserves the original text and yields zero pairs for that token. The full database showed zero releases and no active pointer after rollback. VACUUM FULL reclaimed rolled-back space in that dedicated database before retry.

Observed minimum free space across the sampled import/retry log was 24.7 GiB. The largest observed whole-cluster base and WAL samples were 20.4 GiB and 1.00 GiB. These periodic samples include the separate smoke database and can miss short peaks. [Disk samples](storage-samples.json).

## Frozen matching correctness

Scored panel v1.1.0 with SHA-256 `21cdacbf450dd97005d3542213b85978b95af484c65d915dd097c6130aaf845e`. Labels were made from the raw archived VCF and independent sequence edits in shared, flanked FASTA windows. Regenerating the panel from the pinned inputs produced byte-identical JSON.

| Scope | Matcher | Cases | Exact ID sets | ID TP | ID FP | ID FN | Correct rejections |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| full | exact | 51 | 43/51 | 20 | 0 | 8 | 15/15 |
| full | normalized | 51 | 51/51 | 28 | 0 | 0 | 15/15 |
| synthetic | exact | 4 | 3/4 | 1 | 0 | 2 | 1/1 |
| synthetic | normalized | 4 | 4/4 | 3 | 0 | 0 | 1/1 |

Unresolved normalized discrepancies: **0**. The archived cases and synthetic fixture have separate counts. The exact matcher compares raw tuples after the same alias and REF checks as the normalized matcher. [Cases and category results](matching-correctness.json).

## Paired database and HTTP latency

The full-scope workload has 48 frozen requests per run, seed `20261101`. Each index configuration timed three one-client runs and one four-client run per surface, following the same warmup protocol. SQL and ordered results were identical across configurations. The timings below are milliseconds. p95 uses the nearest-rank estimator, so small per-class sample sizes make the four-client p95 sensitive to individual requests.

### POSTGRESQL with 1 client(s)

| Class | n per configuration | Baseline p50 / p95 | Indexed p50 / p95 | p95 change | Errors baseline / indexed |
| --- | ---: | ---: | ---: | ---: | ---: |
| allele_id_hit | 12 | 253.56 / 279.67 | 0.15 / 0.36 | -100% | 0 / 0 |
| coordinate_narrow | 12 | 114.12 / 139.23 | 0.28 / 0.43 | -100% | 0 / 0 |
| coordinate_wide | 12 | 188.16 / 431.67 | 11.22 / 29.74 | -93% | 0 / 0 |
| filtered | 12 | 167.46 / 321.71 | 152.12 / 166.34 | -48% | 0 / 0 |
| gene_common | 12 | 178.80 / 324.06 | 0.22 / 0.42 | -100% | 0 / 0 |
| gene_rare | 12 | 428.45 / 456.98 | 0.16 / 0.27 | -100% | 0 / 0 |
| identifier_miss | 36 | 248.01 / 271.66 | 0.14 / 0.28 | -100% | 0 / 0 |
| page_two | 12 | 0.31 / 0.36 | 0.19 / 0.24 | -35% | 0 / 0 |
| rs_hit | 12 | 241.14 / 261.02 | 0.16 / 0.32 | -100% | 0 / 0 |
| variation_id_hit | 12 | 258.12 / 286.84 | 0.16 / 0.19 | -100% | 0 / 0 |

### POSTGRESQL with 4 client(s)

| Class | n per configuration | Baseline p50 / p95 | Indexed p50 / p95 | p95 change | Errors baseline / indexed |
| --- | ---: | ---: | ---: | ---: | ---: |
| allele_id_hit | 4 | 419.89 / 428.10 | 0.19 / 0.29 | -100% | 0 / 0 |
| coordinate_narrow | 4 | 191.05 / 196.85 | 0.43 / 0.48 | -100% | 0 / 0 |
| coordinate_wide | 4 | 473.28 / 696.96 | 18.86 / 41.76 | -94% | 0 / 0 |
| filtered | 4 | 275.21 / 580.89 | 314.69 / 322.97 | -44% | 0 / 0 |
| gene_common | 4 | 269.96 / 528.07 | 0.32 / 0.58 | -100% | 0 / 0 |
| gene_rare | 4 | 760.58 / 768.29 | 0.32 / 0.56 | -100% | 0 / 0 |
| identifier_miss | 12 | 401.85 / 702.53 | 0.17 / 0.40 | -100% | 0 / 0 |
| page_two | 4 | 0.59 / 1.01 | 0.43 / 0.58 | -43% | 0 / 0 |
| rs_hit | 4 | 403.43 / 441.99 | 0.37 / 0.58 | -100% | 0 / 0 |
| variation_id_hit | 4 | 450.21 / 464.89 | 0.29 / 0.45 | -100% | 0 / 0 |

### HTTP with 1 client(s)

| Class | n per configuration | Baseline p50 / p95 | Indexed p50 / p95 | p95 change | Errors baseline / indexed |
| --- | ---: | ---: | ---: | ---: | ---: |
| allele_id_hit | 12 | 285.18 / 332.56 | 1.11 / 1.54 | -100% | 0 / 0 |
| coordinate_narrow | 12 | 129.18 / 146.05 | 1.38 / 1.68 | -99% | 0 / 0 |
| coordinate_wide | 12 | 253.80 / 491.65 | 12.84 / 30.33 | -94% | 0 / 0 |
| filtered | 12 | 193.96 / 365.10 | 156.62 / 171.06 | -53% | 0 / 0 |
| gene_common | 12 | 214.17 / 395.13 | 1.36 / 1.95 | -100% | 0 / 0 |
| gene_rare | 12 | 480.75 / 539.85 | 1.12 / 1.55 | -100% | 0 / 0 |
| identifier_miss | 36 | 282.87 / 314.72 | 1.08 / 1.44 | -100% | 0 / 0 |
| page_two | 12 | 1.81 / 2.00 | 1.27 / 1.45 | -27% | 0 / 0 |
| rs_hit | 12 | 270.85 / 303.79 | 1.12 / 1.49 | -100% | 0 / 0 |
| variation_id_hit | 12 | 292.97 / 343.96 | 1.07 / 1.19 | -100% | 0 / 0 |

### HTTP with 4 client(s)

| Class | n per configuration | Baseline p50 / p95 | Indexed p50 / p95 | p95 change | Errors baseline / indexed |
| --- | ---: | ---: | ---: | ---: | ---: |
| allele_id_hit | 4 | 511.78 / 546.67 | 2.02 / 2.71 | -100% | 0 / 0 |
| coordinate_narrow | 4 | 224.25 / 228.45 | 3.52 / 4.75 | -98% | 0 / 0 |
| coordinate_wide | 4 | 496.48 / 925.92 | 21.52 / 40.09 | -96% | 0 / 0 |
| filtered | 4 | 329.42 / 723.08 | 304.86 / 335.09 | -54% | 0 / 0 |
| gene_common | 4 | 318.03 / 643.43 | 2.88 / 3.71 | -99% | 0 / 0 |
| gene_rare | 4 | 931.11 / 966.17 | 3.01 / 4.03 | -100% | 0 / 0 |
| identifier_miss | 12 | 516.69 / 832.87 | 2.15 / 3.43 | -100% | 0 / 0 |
| page_two | 4 | 3.35 / 4.66 | 3.34 / 3.72 | -20% | 0 / 0 |
| rs_hit | 4 | 486.26 / 517.04 | 3.05 / 3.35 | -99% | 0 / 0 |
| variation_id_hit | 4 | 522.68 / 527.72 | 2.53 / 4.23 | -99% | 0 / 0 |

For one-client PostgreSQL p95, the improved classes were allele_id_hit, coordinate_narrow, coordinate_wide, filtered, gene_common, gene_rare, identifier_miss, rs_hit, variation_id_hit. Slower classes were none. Changes of at most 1 ms or 10% occurred in page_two.

For one-client HTTP p95, the improved classes were allele_id_hit, coordinate_narrow, coordinate_wide, filtered, gene_common, gene_rare, identifier_miss, rs_hit, variation_id_hit. Slower classes were none. Changes of at most 1 ms or 10% occurred in page_two.

See [the frozen workload](search-workload.json), [baseline latencies](search-baseline.json) and [indexed latencies](search-indexed.json) for actual request parameters, samples, digests, warmup and timeout details.

### Query plans and index cost

| Representative query | Phase 1 integrity indexes | Additional search indexes |
| --- | --- | --- |
| allele_id_hit | Seq Scan (source_identifier), Index Scan (source_record_pkey) | Index Only Scan (source_identifier_release_kind_value_ordinal_idx), Index Scan (source_record_pkey) |
| coordinate_narrow | Seq Scan (source_record), Index Only Scan (normalized_variant_pkey), Index Scan (source_record_pkey) | Index Only Scan (normalized_variant_pkey), Index Only Scan (source_record_release_normalized_idx), Index Scan (source_record_pkey) |
| coordinate_wide | Index Scan (source_record_pkey), Index Only Scan (normalized_variant_pkey) | Index Scan (source_record_pkey), Index Only Scan (normalized_variant_pkey) |
| filtered | Seq Scan (record_gene), Index Scan (annotation_pkey), Index Scan (source_record_pkey) | Seq Scan (source_record), Index Scan (record_gene_release_symbol_ordinal_idx), Index Scan (annotation_pkey) |
| gene_common | Index Only Scan (record_gene_pkey), Index Scan (source_record_pkey) | Index Scan (record_gene_release_symbol_ordinal_idx), Index Scan (source_record_pkey) |
| gene_rare | Index Only Scan (record_gene_pkey), Index Scan (source_record_pkey) | Index Scan (record_gene_release_symbol_ordinal_idx), Index Scan (source_record_pkey) |
| identifier_miss | Seq Scan (source_identifier), Index Scan (source_record_pkey) | Index Only Scan (source_identifier_release_kind_value_ordinal_idx), Index Scan (source_record_pkey) |
| page_two | Index Only Scan (record_gene_pkey), Index Scan (source_record_pkey) | Index Scan (record_gene_release_symbol_ordinal_idx), Index Scan (source_record_pkey) |
| rs_hit | Seq Scan (source_identifier), Index Scan (source_record_pkey) | Index Only Scan (source_identifier_release_kind_value_ordinal_idx), Index Scan (source_record_pkey) |
| variation_id_hit | Seq Scan (source_identifier), Index Scan (source_record_pkey) | Index Only Scan (source_identifier_release_kind_value_ordinal_idx), Index Scan (source_record_pkey) |

The identifier B-tree replaced representative sequential scans for all three ID namespaces. The expression B-tree narrowed the case-insensitive gene lookup. The existing normalized allele primary key already served coordinate ranges in the baseline. A narrow range switched from scanning source records to looking them up by the new normalized-allele join index. The wide representative retained its prior index path. The filtered representative still scanned source records and probed source annotations, which accounts for its remaining latency.

The measured SQL retained the same query statements. Inspect the scan and join paths and buffer counts in [baseline EXPLAIN JSON](plans-baseline.json) and [indexed EXPLAIN JSON](plans-indexed.json). PostgreSQL documentation describes the plan fields and the expression index behavior. [EXPLAIN](https://www.postgresql.org/docs/17/sql-explain.html) · [Expression indexes](https://www.postgresql.org/docs/17/indexes-expressional.html)

Database size after migration was 20,558.7 MiB. The three new indexes occupied 2,470.7 MiB together.

- `record_gene_release_symbol_ordinal_idx` occupied 524.8 MiB.
- `source_identifier_release_kind_value_ordinal_idx` occupied 1,400.8 MiB.
- `source_record_release_normalized_idx` occupied 545.1 MiB.

## Batch annotation

Three warm timed repetitions followed one warmup at each size. Times below are medians. The common callable used the full snapshot and returned a match for every input.

| Items | Total ms | Normalize and revalidate ms | Lookup and assemble ms | Items/s |
| ---: | ---: | ---: | ---: | ---: |
| 100 | 10.51 | 8.02 | 1.44 | 9,518 |
| 1,000 | 28.94 | 14.61 | 8.65 | 34,560 |
| 10,000 | 237.52 | 84.14 | 107.02 | 42,102 |

[Batch inputs and timings](batch.json).

## Test scope and limitations

The offline suite passed 36 tests with PostgreSQL enabled. A disposable database verified a fresh upgrade to head and downgrade. The indexed experiment also upgrades the original Phase 1 revision on the same full database. The separate [Phase 1 smoke report](../smoke.json) retains real October to November activation and rollback evidence. Its database still shows the same active November smoke release and Phase 1 revision. The offline tests retain the synthetic refresh and failure evidence. The local CLI returned Variation ID 3385321 for a verified input and rejected the same tuple with GRCh37.

A second full October snapshot and a full-to-full update comparison were optional and left unrun. Results are for one native macOS host under a warm-cache protocol. Container execution was outside the measured environment. The public test panel concentrates on chromosome 1 and deliberately targets specific behaviors. The records are source-reported research data. No clinical-validity claim is made.
