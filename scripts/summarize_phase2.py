"""Render the measured Phase 2 implementation report from its JSON evidence."""
import json
from pathlib import Path
from statistics import median

ROOT = Path("reports/phase2")


def artifact(name):
    return json.loads((ROOT / name).read_text())


def percent(a, b):
    return f"{(b-a)/a:+.0%}" if a else "—"


def mib(n):
    return f"{n / 2**20:,.1f}"


def plans_nodes(plans, category):
    found = []

    def visit(plan):
        node = plan["Node Type"]
        table = plan.get("Relation Name")
        index = plan.get("Index Name")
        if table or index:
            name = f"{node} ({index or table})"
            if name not in found:
                found.append(name)
        for child in plan.get("Plans", []):
            visit(child)

    visit(plans[category][0]["Plan"])
    return ", ".join(found)


def report():
    launch = artifact("full-november.json")
    verified = artifact("full-verification.json")
    correctness = artifact("matching-correctness.json")
    workload = artifact("search-workload.json")
    before = artifact("search-baseline.json")
    after = artifact("search-indexed.json")
    batch = artifact("batch.json")
    plans_before = artifact("plans-baseline.json")["plans"]
    plans_after = artifact("plans-indexed.json")["plans"]
    resources = artifact("storage-samples.json")
    ident = launch["release_id"]
    assert launch["provenance"]["identity"]["scope"] == "full"
    assert all(item["scope"] == "full" and item["release_id"] == ident
               for item in (verified, workload, before, after, batch))
    assert before["ordered_result_digests"] == after["ordered_result_digests"]
    p = launch["provenance"]
    m = launch["metrics"]
    d = {
        p["source"]["filename"]: p["source"],
        **{file["filename"]: file for file in p["reference_files"].values()},
    }
    text = [
        "# Phase 2 implementation report", "",
        "The complete November ClinVar source was imported into a separate PostgreSQL database. "
        "Search, detail, metadata and local matching are implemented. The fixed query workload ran against "
        "the same full snapshot before and after the search-index migration.", "",
        "## Implementation and reproduction", "",
        "- `src/gvap/catalog.py` and `api.py` add release-scoped search and detail, metadata, source-level "
        "filters and cursor pagination.",
        "- `src/gvap/matching.py` and the CLI add ordered, structured local matching with original REF checks, "
        "batch normalization and all matching records.",
        "- `src/gvap/database.py` handles nonconforming GENEINFO tokens without losing their raw annotation. "
        "`audit.py` adds full-scope sampling, and `migrations/versions/0002_search_indexes.py` adds reversible B-tree paths.",
        "- `scripts/` contains the independent panel freezer, scorer, full-run verification, benchmark and report generator. "
        "`benchmarks/` holds the versioned frozen labels. `tests/test_phase2.py` exercises the API and matching service.",
        "- `pyproject.toml` and `uv.lock` pin the API and benchmark dependencies. "
        "The Docker build context includes the frozen files needed by offline tests.",
        "", "The exact setup, ingestion, API, score, benchmark and downgrade commands are in "
        "[reproduction.md](reproduction.md). Endpoint definitions and examples are in the [README](../../README.md).",
        "", "## Environment", "",
        f"Python {p['tools']['python']}, PostgreSQL {p['tools']['postgresql']}, SQLAlchemy {p['tools']['SQLAlchemy']}, "
        f"Alembic {p['tools']['alembic']}, psycopg {p['tools']['psycopg']}, "
        f"pysam {p['tools']['pysam']} with HTSlib {p['tools']['pysam_htslib']}, "
        f"bcftools {p['tools']['bcftools']} with HTSlib {p['tools']['bcftools_htslib']}, uv 0.12.17, pytest 9.0.2, "
        + ", ".join(f"{key} {after['environment']['versions'][key]}" for key in ("fastapi", "uvicorn", "httpx")) + ".",
        "",
        f"Native hardware and OS were {', '.join(after['environment']['hardware_model_cpu_ram'])} "
        f"(model, logical CPU count, RAM bytes) on {after['environment']['platform']}. PostgreSQL settings and "
        "per-relation and per-index sizes appear in both latency JSON files. Import session settings were "
        "`work_mem=128MB` and `maintenance_work_mem=256MB`.",
        "", "## Full November import", "",
        f"Release ID `{ident}`. Assembly `{p['assembly']['accession']}`. Scope `full`.", "",
        "| Verified object | MD5 | SHA-256 |", "| --- | --- | --- |",
    ]
    for name, receipt in d.items():
        text.append(f"| {name} | `{receipt['md5']}` | `{receipt['sha256']}` |")
    for name, receipt in p["derived_files"].items():
        text.append(f"| Derived {name} | `{receipt['md5']}` | `{receipt['sha256']}` |")
    text += [
        "",
        f"Scanned and selected **{m['scanned']:,}** records. Accepted **{m['accepted']:,}** and rejected "
        f"**{sum(m['rejected'].values()):,}**, reconciling for every chromosome. "
        f"The snapshot has **{m['distinct_alleles']:,}** normalized alleles, "
        f"**{m['distinct_variation_ids']:,}** Variation IDs, "
        f"{m['germline_conflict_rows']:,} explicit germline-conflict rows and "
        f"{m['contributing_germline_scv_links']:,} contributing germline SCV links.",
        "",
        "Rejected totals were " + ", ".join(f"`{key}` {value:,}" for key, value in sorted(m["rejected"].items()))
        + ". The per-chromosome counters and reason breakdowns are in [full-november.json](full-november.json).",
        "",
        f"End-to-end ingestion took **{launch['invocation_seconds']:,.2f} s** "
        f"({m['scanned']/launch['invocation_seconds']:,.0f} scanned rows/s end to end).",
        "",
        "| Stage | Seconds | Rows/s |", "| --- | ---: | ---: |",
    ]
    for key in ("verify_inputs_and_reference", "scan_and_prefilter", "normalization", "revalidation_and_copy",
                "database_insert", "database_validation"):
        throughput = m["stage_rows_per_second"].get(key)
        text.append(f"| {key} | {m['stage_seconds'][key]:,.2f} | {f'{throughput:,.0f}' if throughput else '—'} |")
    text += [
        "",
        f"PostgreSQL reported {mib(m['database_bytes'])} MiB at validation inside the transaction, which still held "
        f"staging. The prepared baseline database occupied {mib(before['environment']['database_bytes'])} MiB after commit.",
        "",
        f"The {verified['repeat_seconds']:.2f} s same-input rerun reused the release, verified the database totals "
        "and preserved the active pointer and all six sample content fingerprints. The audit sampled "
        f"{len(verified['audit']['records'])} original source rows and normalized tuples, including "
        f"{', '.join(verified['audited_shapes'])}, a germline conflict and contributing SCV. "
        f"The whole-release check counted {verified['changed_allele_tuple_count']:,} source records with changes "
        "to position, REF or ALT during normalization. The independent panel separately tests shifted queries. "
        "[Full audit and rerun evidence](full-verification.json).",
        "",
        "The first **full-scope** attempt rolled back after 618.78 s at gene insertion. An invalid GENEINFO token "
        "produced a null pair through the scalar SQL expression. The corrected set-returning expression preserves "
        "the original text and yields zero pairs for that token. The full database showed zero releases and no "
        "active pointer after rollback. VACUUM FULL reclaimed rolled-back space in that dedicated database before retry.",
        "",
        f"Observed minimum free space across the sampled import/retry log was {resources['minimum_available_kib']/2**20:.1f} GiB. "
        f"The largest observed whole-cluster base and WAL samples were "
        f"{resources['maximum_cluster_base_kib']/2**20:.1f} GiB and {resources['maximum_wal_kib']/2**20:.2f} GiB. "
        "These periodic samples include the separate smoke database and can miss short peaks. "
        "[Disk samples](storage-samples.json).",
        "",
        "## Frozen matching correctness", "",
        f"Scored panel v{correctness['panel_version']} with SHA-256 `{correctness['panel_sha256']}`. "
        "Labels were made from the raw archived VCF and independent sequence edits in shared, flanked FASTA windows. "
        "Regenerating the panel from the pinned inputs produced byte-identical JSON.",
        "",
        "| Scope | Matcher | Cases | Exact ID sets | ID TP | ID FP | ID FN | Correct rejections |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for key in ("full", "synthetic"):
        for mode in ("exact", "normalized"):
            k = correctness[key][mode]["categories"]["all"]
            text.append(f"| {key} | {mode} | {k['cases']} | {k['exact_sets']}/{k['cases']} | "
                        f"{k['id_tp']} | {k['id_fp']} | {k['id_fn']} | "
                        f"{k.get('rejections_correct', 0)}/{k.get('rejections', 0)} |")
    text += [
        "", f"Unresolved normalized discrepancies: **{len(correctness['unresolved_normalized_discrepancies'])}**. "
        "The archived cases and synthetic fixture have separate counts. The exact matcher compares raw tuples "
        "after the same alias and REF checks as the normalized matcher. [Cases and category results](matching-correctness.json).",
        "", "## Paired database and HTTP latency", "",
        f"The full-scope workload has {before['requests_per_run']} frozen requests per run, seed "
        f"`{workload['seed']}`. Each index configuration timed three one-client runs and one four-client run per "
        "surface, following the same warmup protocol. SQL and ordered results were identical across configurations. "
        "The timings below are milliseconds. p95 uses the nearest-rank estimator, so small per-class sample sizes "
        "make the four-client p95 sensitive to individual requests.", "",
    ]
    for surface in ("postgresql", "http"):
        for clients in ("1", "4"):
            left = before["latency"][surface][clients]["per_class"]
            right = after["latency"][surface][clients]["per_class"]
            text += [f"### {surface.upper()} with {clients} client(s)", "",
                     "| Class | n per configuration | Baseline p50 / p95 | Indexed p50 / p95 | p95 change | Errors baseline / indexed |",
                     "| --- | ---: | ---: | ---: | ---: | ---: |"]
            for cls, prior in left.items():
                current = right[cls]
                a50, a95 = (prior[k] for k in ("p50_ms", "p95_ms"))
                b50, b95 = (current[k] for k in ("p50_ms", "p95_ms"))
                text.append(f"| {cls} | {prior['attempts']} | {a50:.2f} / {a95:.2f} | {b50:.2f} / {b95:.2f} | "
                            f"{percent(a95, b95)} | {prior['errors']} / {current['errors']} |")
            text.append("")
    one_clients = [("PostgreSQL", "postgresql"), ("HTTP", "http")]
    for name, surface in one_clients:
        left = before["latency"][surface]["1"]["per_class"]
        right = after["latency"][surface]["1"]["per_class"]
        improved, regressed, small = [], [], []
        for cls, stats in left.items():
            a, b = stats["p95_ms"], right[cls]["p95_ms"]
            if abs(a-b) <= 1.0 or abs(a-b) / a <= 0.10:
                small.append(cls)
            elif b < a:
                improved.append(cls)
            else:
                regressed.append(cls)
        text += [f"For one-client {name} p95, the improved classes were {', '.join(improved) or 'none'}. "
                 f"Slower classes were {', '.join(regressed) or 'none'}. "
                 f"Changes of at most 1 ms or 10% occurred in {', '.join(small) or 'no classes'}.", ""]
    text += [
        "See [the frozen workload](search-workload.json), [baseline latencies](search-baseline.json) and "
        "[indexed latencies](search-indexed.json) for actual request parameters, samples, digests, warmup and timeout details.",
        "", "### Query plans and index cost", "",
        "| Representative query | Phase 1 integrity indexes | Additional search indexes |",
        "| --- | --- | --- |",
    ]
    for cls in plans_before:
        text.append(f"| {cls} | {plans_nodes(plans_before, cls)} | {plans_nodes(plans_after, cls)} |")
    previous = {r["indexname"] for r in before["environment"]["indexes"]}
    new = [r for r in after["environment"]["indexes"] if r["indexname"] not in previous]
    text += [
        "", "The identifier B-tree replaced representative sequential scans for all three ID namespaces. "
        "The expression B-tree narrowed the case-insensitive gene lookup. "
        "The existing normalized allele primary key already served coordinate ranges in the baseline. "
        "A narrow range switched from scanning source records to looking them up by the new normalized-allele join index. "
        "The wide representative retained its prior index path. The filtered representative still scanned source records "
        "and probed source annotations, which accounts for its remaining latency.",
        "",
        "The measured SQL retained the same query statements. Inspect the scan and join paths and buffer counts in "
        "[baseline EXPLAIN JSON](plans-baseline.json) and [indexed EXPLAIN JSON](plans-indexed.json). "
        "PostgreSQL documentation describes the plan fields and the expression index behavior. "
        "[EXPLAIN](https://www.postgresql.org/docs/17/sql-explain.html) · [Expression indexes](https://www.postgresql.org/docs/17/indexes-expressional.html)",
        "",
        f"Database size after migration was {mib(after['environment']['database_bytes'])} MiB. "
        f"The three new indexes occupied {mib(sum(r['bytes'] for r in new))} MiB together.",
        "",
    ]
    for idx in new:
        text.append(f"- `{idx['indexname']}` occupied {mib(idx['bytes'])} MiB.")
    text += ["", "## Batch annotation", "",
             "Three warm timed repetitions followed one warmup at each size. Times below are medians. "
             "The common callable used the full snapshot and returned a match for every input.",
             "", "| Items | Total ms | Normalize and revalidate ms | Lookup and assemble ms | Items/s |",
             "| ---: | ---: | ---: | ---: | ---: |"]
    for size in (100, 1000, 10000):
        rows = batch["timings"][str(size)]
        vals = [median(r[key] for r in rows) for key in (
            "total", "normalization_and_revalidation", "lookup_and_assembly", "items_per_second"
        )]
        text.append(f"| {size:,} | {vals[0]*1000:.2f} | {vals[1]*1000:.2f} | {vals[2]*1000:.2f} | {vals[3]:,.0f} |")
    text += ["", "[Batch inputs and timings](batch.json).",
             "", "## Test scope and limitations", "",
             "The offline suite passed 36 tests with PostgreSQL enabled. A disposable database verified a fresh "
             "upgrade to head and downgrade. The indexed experiment also upgrades the original Phase 1 revision on the "
             "same full database. The separate [Phase 1 smoke report](../smoke.json) retains real October to November "
             "activation and rollback evidence. Its database still shows the same active November smoke release and "
             "Phase 1 revision. The offline tests retain the synthetic refresh and failure evidence. "
             "The local CLI returned Variation ID 3385321 for a verified input and rejected the same tuple with GRCh37.",
             "",
             "A second full October snapshot and a full-to-full update comparison were optional and left unrun. "
             "Results are for one native macOS host under a warm-cache protocol. Container execution was outside "
             "the measured environment. The public test panel concentrates on chromosome 1 and deliberately "
             "targets specific behaviors. The records are source-reported research data. No clinical-validity claim is made.",
             ""]
    (ROOT / "implementation.md").write_text("\n".join(text))


if __name__ == "__main__":
    report()
