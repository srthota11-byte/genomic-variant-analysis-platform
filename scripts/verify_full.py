"""Verify committed full-snapshot content and idempotency on its own DB."""
import argparse
import hashlib
import json
import subprocess
from pathlib import Path
from time import perf_counter

import pysam

from gvap import catalog, database
from gvap.audit import ORDERED, audit_source
from gvap.cli import db_cursor, ingest, json_ready, manifest_from
from gvap.inputs import now, write_json


def content_sample(cursor, ident, scanned):
    slots = sorted({1 + i * (scanned - 1) // 2047 for i in range(2048)})
    content = {}
    for table, order in ORDERED.items():
        if table == "normalized_variant":
            where = """
                WHERE release_id = %(id)s AND (contig, pos, ref, alt) IN (
                    SELECT contig, pos, ref, alt FROM source_record WHERE release_id = %(id)s
                      AND ordinal = ANY(%(slots)s::bigint[])
                )
            """
        else:
            where = "WHERE release_id = %(id)s AND ordinal = ANY(%(slots)s::bigint[])"
        digest = hashlib.sha256()
        count = 0
        for count, row in enumerate(cursor.execute(f"""
            SELECT (to_jsonb(t) - 'release_id')::text AS payload FROM {table} t
            {where} ORDER BY {order}
        """, {"id": ident, "slots": slots}), 1):
            digest.update(row["payload"].encode() + b"\n")
        content[table] = {"rows": count, "sha256": digest.hexdigest()}
    return content


def storage(cursor):
    return cursor.execute("""
        SELECT relname AS name, pg_table_size(oid) AS table_bytes, pg_indexes_size(oid) AS index_bytes,
               pg_total_relation_size(oid) AS total_bytes
        FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind = 'r'
        ORDER BY relname
    """).fetchall()


def verify(db, first, cache, manifest):
    start = perf_counter()
    ident = first["release_id"]
    metrics = first["metrics"]
    assert first["provenance"]["identity"]["scope"] == "full" and not first["reused"]
    assert metrics["scanned"] == metrics["selected"] == metrics["accepted"] + sum(metrics["rejected"].values())
    assert sum(c["selected"] for c in metrics["by_chrom"].values()) == metrics["selected"]
    assert all(c["accepted"] + sum(c["rejected"].values()) == c["selected"] for c in metrics["by_chrom"].values())
    sha = first["provenance"]["reference_files"]["fasta"]["sha256"]
    path = cache / f"derived-{sha}" / "reference.fa"
    with db_cursor(db) as (cursor, _), pysam.FastaFile(str(path)) as fasta:
        assert catalog.resolve(cursor)["id"] == ident
        before = content_sample(cursor, ident, metrics["scanned"])
        tables = storage(cursor)
        pointer = cursor.execute("SELECT * FROM active_release").fetchone()
        changed_count = cursor.execute("""
            SELECT count(*) AS n FROM source_record WHERE release_id = %s
              AND (pos, ref, alt) IS DISTINCT FROM (original_pos, original_ref, original_alt)
        """, (ident,)).fetchone()["n"]
        source = cache / first["provenance"]["source"]["filename"]
        audit = audit_source(cursor, ident, source, fasta, include_edit_types=True)
    shapes = set()
    for row in audit["records"]:
        _, ref, alt = row["normalized"]
        shapes.add("insertion" if len(ref) < len(alt) else "deletion" if len(ref) > len(alt) else "SNV")
    shifted = any(r["original"] != r["normalized"] for r in audit["records"])
    assert shapes == {"SNV", "insertion", "deletion"} and audit["conflict_present"] and audit["germline_scv_present"]
    assert shifted == bool(changed_count)
    repeat = ingest(db, cache, manifest, "november", "full", True)
    with db_cursor(db) as (cursor, _):
        after = content_sample(cursor, ident, metrics["scanned"])
        assert cursor.execute("SELECT * FROM active_release").fetchone() == pointer
    assert repeat["release_id"] == ident and repeat["reused"] and repeat["metrics"] == metrics and before == after
    return {
        "scope": "full", "release_id": ident, "completed_at": now(), "audit": audit,
        "audited_shapes": sorted(shapes), "changed_tuple_present": shifted, "changed_allele_tuple_count": changed_count,
        "storage_at_verification": tables, "repeat_seconds": repeat["invocation_seconds"],
        "rerun_reused": True, "active_pointer_unchanged": True,
        "rerun_observed_counts": repeat["observed_counts"],
        "fingerprint_selection": "2,048 evenly spaced physical ordinals from 1 to scanned, including endpoints; absent rejected ordinals skipped",
        "fingerprints_before": before, "fingerprints_after": after,
        "disk_now": subprocess.run(["df", "-k", "."], capture_output=True, text=True, check=True).stdout,
        "verify_seconds": perf_counter() - start,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", default=Path(".cache/inputs"), type=Path)
    parser.add_argument("--manifest", default=Path("inputs.json"), type=Path)
    parser.add_argument("--first", default=Path("reports/phase2/full-november.json"), type=Path)
    parser.add_argument("--out", default=Path("reports/phase2/full-verification.json"), type=Path)
    args = parser.parse_args()
    db = database.engine()
    try:
        write_json(args.out, json_ready(verify(db, json.loads(args.first.read_text()), args.cache, manifest_from(args.manifest))))
    finally:
        db.dispose()
    print(f"wrote {args.out}")
