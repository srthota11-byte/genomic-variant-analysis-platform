"""Build the bounded public extract and checked, precomputed walkthrough."""
import hashlib
import json
from pathlib import Path

from gvap import catalog, database, matching, upload
from gvap.cli import db_cursor, json_ready, manifest_from
from gvap.variants import COLUMNS

ROOT = Path("web/public/demo")
FULL = Path("reports/phase2")
RELEASE_ID = "62fc2f4d7c08c49ee48b00e9a7b923d0391d5765aa7905041d989ec0724d2ea9"
GENES = ("BRCA1", "BRCA2", "TP53", "CFTR", "BRAF", "LDLR", "HBB", "DMD")
CHROMS = ("1", "7", "11", "13", "17", "19", "X")
GROUPS = {
    "snv": "length(ref) = 1 AND length(alt) = 1",
    "insertion": "length(alt) > length(ref)",
    "deletion": "length(ref) > length(alt)",
    "missing_germline": """NOT EXISTS (SELECT 1 FROM annotation a
       WHERE a.release_id=r.release_id AND a.ordinal=r.ordinal AND a.field='CLNSIG')""",
}
FIELDS = {
    "CLNSIG": ("Benign", "Likely_benign", "Uncertain_significance", "Likely_pathogenic", "Pathogenic"),
    "CLNREVSTAT": ("criteria_provided,_single_submitter", "criteria_provided,_multiple_submitters,_no_conflicts",
                   "reviewed_by_expert_panel", "practice_guideline", "no_assertion_criteria_provided"),
}


def stable(value):
    return (json.dumps(json_ready(value), sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode()


def report(name):
    return json.loads((FULL / name).read_text())


def benchmark_summary():
    before, after = report("search-baseline.json"), report("search-indexed.json")
    correctness = report("matching-correctness.json")
    batch = report("batch.json")
    from statistics import median
    return {
        "scope": "Full local November catalog", "release": before["release_id"],
        "request_count": sum(len(run) for stage in (before, after) for surface in stage["latency"].values()
                             for config in surface.values() for run in config["runs"]),
        "requests_per_run": before["requests_per_run"], "one_client_runs": 3, "four_client_runs": 1,
        "cache": before["cache"], "hardware": before["environment"]["hardware_model_cpu_ram"],
        "database_bytes_added": after["environment"]["database_bytes"] - before["environment"]["database_bytes"],
        "latency": {surface: {
            clients: {key: {"baseline": entry, "indexed": after["latency"][surface][clients]["per_class"][key]}
                      for key, entry in grouped["per_class"].items()}
            for clients, grouped in settings.items()
        } for surface, settings in before["latency"].items()},
        "correctness": {scope: {mode: correctness[scope][mode]["categories"]["all"]
                                 for mode in ("exact", "normalized")} for scope in ("full", "synthetic")},
        "panel_version": correctness["panel_version"],
        "batch": {size: median(trial["total"] for trial in runs) for size, runs in batch["timings"].items()},
    }


def generate_demo(db, reference):
    with db_cursor(db) as (cursor, _):
        release = catalog.resolve(cursor, RELEASE_ID)
        if release["scope"] != "full":
            raise ValueError("the pinned source release must have full scope")
        provenance = release["provenance"]
        contigs = catalog.contigs_for(cursor, release)
        ids = set()
        for gene in GENES:
            page = catalog.search(cursor, catalog.Search("gene", gene, limit=18), RELEASE_ID)
            ids.update(row["ordinal"] for row in page["hits"])
        for label in CHROMS:
            ids.update(r["ordinal"] for r in cursor.execute("""
                SELECT ordinal FROM source_record WHERE release_id=%s AND contig=%s
                ORDER BY ordinal LIMIT 8
            """, (RELEASE_ID, contigs[label].accession)))
        for condition in GROUPS.values():
            ids.update(r["ordinal"] for r in cursor.execute(f"""
                SELECT ordinal FROM source_record r WHERE release_id=%s AND {condition} ORDER BY ordinal LIMIT 6
            """, (RELEASE_ID,)))
        for field, tokens in FIELDS.items():
            for token in tokens:
                ids.update(r["ordinal"] for r in cursor.execute("""
                    SELECT ordinal FROM annotation WHERE release_id=%s AND field=%s AND value=%s
                    ORDER BY ordinal LIMIT 6
                """, (RELEASE_ID, field, token)))
        for field in ("CLNSIGCONF", "CLNSIGSCV"):
            ids.update(r["ordinal"] for r in cursor.execute("""
                SELECT ordinal FROM annotation WHERE release_id=%s AND field=%s AND value NOT IN ('', '.')
                ORDER BY ordinal LIMIT 6
            """, (RELEASE_ID, field)))
        panel = json.loads(Path("benchmarks/matching-panel-v1.1.json").read_text())
        examples = []
        for category in ("exact_snv", "shifted_insertion", "shifted_deletion", "valid_miss", "wrong_ref", "unsupported"):
            case = next(r for r in panel["public"]["cases"] if r["category"] == category)
            ids.update(r["ordinal"] for r in case.get("window", {}).get("equivalent_source_rows", []))
            examples.append((case["input"], case["expected_status"], case["expected_ids"]))
        records = []
        for ordinal in sorted(ids):
            row = catalog.detail(cursor, f"{RELEASE_ID}:{ordinal}")
            del row["provenance"]
            records.append(row)
        selection = {
            "release_id": RELEASE_ID,
            "rule": "Deduplicated union of the first rows by source ordinal within each group, plus source records for walkthrough cases.",
            "genes_first_18_each": GENES, "chromosomes_first_8_each": CHROMS,
            "edit_and_missing_groups_first_6_each": tuple(GROUPS), "annotation_tokens_first_6_each": FIELDS,
            "nonempty_first_6_each": ("CLNSIGCONF", "CLNSIGSCV"),
            "walkthrough": "First frozen v1.1 case in each of six categories, plus one malformed synthetic row.",
        }
        metadata = catalog.metadata(release) | {
            "scope": "subset", "source_scope": "full", "annotation_enabled": False,
            "counts": {
                "scanned": None, "selected": len(records), "accepted": len(records), "rejected": {},
                "distinct_alleles": len({tuple(row["normalized"].values()) for row in records}),
                "distinct_variation_ids": len({i["value"] for row in records for i in row["identifiers"]
                                              if i["kind"] == "variation_id"}),
            },
        }
        subset = {
            "records": records, "metadata": metadata, "selection": selection, "contigs": list(contigs.values()),
            "info_definitions": provenance["vcf_info_definitions"],
        }
        from dataclasses import asdict
        subset["contigs"] = [asdict(c) for c in subset["contigs"]]
    vcf = "\n".join([
        "##fileformat=VCFv4.2", "##reference=GRCh38", COLUMNS,
        *(f"{item['contig']}\t{item['pos']}\t.\t{item['ref']}\t{item['alt']}\t.\t.\t."
          for item, _, _ in examples),
        "1\tinvalid\t.\tA\tG\t.\t.\t.", "",
    ]).encode()
    annotated = upload.annotate(db, reference, vcf, RELEASE_ID)
    retained = {r["record_id"] for r in records}
    for row, (_, status, expected_ids) in zip(annotated["results"], examples):
        assert row["status"] == status
        subset_hits = [hit for hit in row["matches"] if hit["record_id"] in retained]
        assert sorted({value for hit in subset_hits for value in hit["variation_ids"]}) == expected_ids
        row["matches"] = subset_hits
    assert annotated["results"][-1]["status"] == "malformed"
    del annotated["seconds"]
    annotated.update(scope="subset", matcher="precomputed", verified_against_displayed_subset=True)
    ROOT.mkdir(parents=True, exist_ok=True)
    content = stable(subset)
    (ROOT / "subset.json").write_bytes(content)
    (ROOT / "manifest.json").write_bytes(stable({
        **selection, "assembly_accession": metadata["assembly_accession"],
        "records": len(records), "sha256": hashlib.sha256(content).hexdigest(),
        "source_sha256": metadata["source"]["sha256"],
    }))
    (ROOT / "example.vcf").write_bytes(vcf)
    (ROOT / "walkthrough.json").write_bytes(stable(annotated))
    (ROOT / "benchmarks.json").write_bytes(stable(benchmark_summary()))


if __name__ == "__main__":
    db = database.engine()
    try:
        generate_demo(db, matching.verified(Path(".cache/inputs"), manifest_from(Path("inputs.json"))))
    finally:
        db.dispose()
    print((ROOT / "manifest.json").read_text())
