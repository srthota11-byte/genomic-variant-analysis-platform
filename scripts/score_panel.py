"""Score the frozen independent panel through both production matchers."""
import argparse
import hashlib
import io
import json
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

import pysam
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine

from gvap import database, matching
from gvap.cli import db_cursor, manifest_from
from gvap.inputs import write_json
from gvap.variants import COLUMNS, Contig, read_header

FIXTURE_DATE = "2000-01-01"


def build_fixture(url, panel, root):
    # Use a dedicated database. This avoids touching either real snapshot.
    db = create_engine(url)
    with db_cursor(db) as (cursor, _):
        if cursor.execute("SELECT 1 FROM information_schema.tables WHERE table_schema = current_schema()").fetchone():
            raise ValueError("fixture database must be empty")
    config = Config("alembic.ini")
    # Use the migration's shared connection path without modifying process URL.
    with db.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0001_snapshot")
    fasta_path = root / "fixture.fa"
    accession = panel["contig"]
    fasta_path.write_text(f">{accession}\n{panel['reference']}\n")
    pysam.faidx(str(fasta_path))
    header = '\n'.join([
        '##fileformat=VCFv4.1', f'##fileDate={FIXTURE_DATE}', '##source=ClinVar', '##reference=GRCh38',
        '##ID=<Description="ClinVar Variation ID">', COLUMNS,
    ])
    text = header + "\n" + "".join(f"1\t{p}\t{i}\t{r}\t{a}\t.\t.\t.\n"
                                    for p, r, a, i in panel["raw_records"])
    identity = {"scope": "test", "source_date": FIXTURE_DATE, "source_sha256": hashlib.sha256(text.encode()).hexdigest()}
    assembly = {"accession": panel["assembly_accession"], "name": "GRCh38.p14",
                "vcf_source": "ClinVar", "vcf_reference": "GRCh38"}
    contigs = {"1": Contig("1", accession, len(panel["reference"]), ("1", "chr1", accession))}
    with pysam.FastaFile(str(fasta_path)) as fasta, io.StringIO(text) as source:
        _, defs = read_header(source, assembly, FIXTURE_DATE)
        database.load(db, identity=identity, provenance={"assembly": assembly}, assembly=assembly,
                      source=source, definitions=defs, contigs=contigs, fasta=fasta, fasta_path=fasta_path,
                      selection=None, scratch=root, metrics={"stage_seconds": {}}, activate=True)
    return db, matching.Reference(fasta_path, root, {})


def cases_results(db, reference, cases, label):
    outcomes = {}
    for mode in ("exact", "normalized"):
        with db_cursor(db) as (cursor, _):
            result = matching.match(cursor, reference, [case["input"] for case in cases], mode=mode)
        scores = defaultdict(Counter)
        details = []
        for case, observed in zip(cases, result["results"], strict=True):
            expected = set(case["expected_ids"])
            found = {value for row in observed["matches"] for value in row["variation_ids"]}
            rejection = case["expected_status"] not in ("matched", "valid_miss")
            success = expected == found and case["expected_status"] == observed["status"]
            for group in ("all", case["category"]):
                counters = scores[group]
                counters.update(cases=1, id_tp=len(expected & found), id_fp=len(found - expected),
                                id_fn=len(expected - found), exact_sets=int(expected == found),
                                status_correct=int(case["expected_status"] == observed["status"]))
                if rejection:
                    counters.update(rejections=1, rejections_correct=int(success))
                else:
                    counters.update(eligible=1, eligible_correct=int(success))
            details.append({"id": case["id"], "category": case["category"], "expected_ids": sorted(expected),
                            "observed_ids": sorted(found), "expected_status": case["expected_status"],
                            "observed_status": observed["status"], "reason": observed["reason"],
                            "record_ids": [row["record_id"] for row in observed["matches"]], "pass": success})
        outcomes[mode] = {
            "release_id": result["release_id"], "scope": label, "seconds": result["seconds"],
            "categories": {key: dict(value) | {"exact_set_accuracy": value["exact_sets"] / value["cases"]}
                           for key, value in scores.items()},
            "cases": details,
        }
    return outcomes


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture-url", required=True)
    parser.add_argument("--panel", type=Path, default=Path("benchmarks/matching-panel-v1.1.json"))
    parser.add_argument("--cache", type=Path, default=Path(".cache/inputs"))
    parser.add_argument("--out", type=Path, default=Path("reports/phase2/matching-correctness.json"))
    args = parser.parse_args()
    raw = args.panel.read_bytes()
    panel = json.loads(raw)
    public = panel["public"]
    db = database.engine()
    try:
        with db_cursor(db) as (cursor, _):
            release = matching.catalog.resolve(cursor)
            if (release["scope"] != "full" or release["provenance"]["source"]["sha256"] != public["source"]["sha256"]
                    or release["provenance"]["derived_files"] != public["derived_reference"]):
                raise ValueError("active snapshot does not match the frozen panel provenance")
        outcomes = {"panel_version": panel["version"], "panel_sha256": hashlib.sha256(raw).hexdigest(),
                    "full": cases_results(db, matching.verified(args.cache, manifest_from(Path("inputs.json"))),
                                          public["cases"], "full")}
        with TemporaryDirectory() as scratch:
            fixture, reference = build_fixture(args.fixture_url, panel["synthetic"], Path(scratch))
            try:
                outcomes["synthetic"] = cases_results(fixture, reference, panel["synthetic"]["cases"], "synthetic")
            finally:
                with fixture.begin() as conn:
                    config = Config("alembic.ini")
                    config.attributes["connection"] = conn
                    command.downgrade(config, "base")
                    conn.exec_driver_sql("DROP TABLE alembic_version")
                fixture.dispose()
        failures = [case for key in ("full", "synthetic") for case in outcomes[key]["normalized"]["cases"]
                    if not case["pass"]]
        outcomes["unresolved_normalized_discrepancies"] = failures
        write_json(args.out, outcomes)
        print(f"wrote {args.out} with {len(failures)} normalized discrepancies")
        if failures:
            raise SystemExit(1)
    finally:
        db.dispose()
