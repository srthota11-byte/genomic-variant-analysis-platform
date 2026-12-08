"""Phase 1 command-line entry points."""
import argparse
import json
import platform
import subprocess
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path
from time import perf_counter

import psycopg
import pysam
from psycopg.rows import dict_row
from sqlalchemy.exc import SQLAlchemyError

from gvap import database
from gvap.audit import audit_source, fingerprint
from gvap.inputs import cached, fetch_all, now, prepare_fasta, write_json
from gvap.variants import POLICY, SMOKE, assembly_report, open_vcf, read_header, tool_versions


def manifest_from(path):
    return json.loads(path.read_text())


@contextmanager
def db_cursor(db):
    with db.begin() as connection:
        pg = connection.connection.driver_connection
        with pg.cursor(row_factory=dict_row) as cursor:
            yield cursor, pg


def verified_reference(cache, manifest):
    specs = manifest["reference"]
    compressed, fasta_metadata = cached(cache, specs["fasta"])
    report_path, report_metadata = cached(cache, specs["report"])
    fasta_path, derived = prepare_fasta(cache, compressed, fasta_metadata["sha256"])
    return fasta_path, report_path, {"fasta": fasta_metadata, "report": report_metadata}, derived


def ingest(db, cache, manifest, source_name, scope, activate):
    start = perf_counter()
    source_path, source_metadata = cached(cache, manifest["sources"][source_name])
    fasta_path, report_path, ref_metadata, derived = verified_reference(cache, manifest)
    assembly = manifest["assembly"]
    date = source_metadata["source_date"]
    selection = SMOKE if scope == "smoke" else None
    identity = {
        "source_sha256": source_metadata["sha256"], "assembly": assembly["accession"],
        "reference_sha256": {k: v["sha256"] for k, v in ref_metadata.items()},
        "policy": POLICY, "bcftools": tool_versions(), "source_date": date,
        "scope": scope, "selection": selection,
    }
    with db_cursor(db) as (cursor, _):
        postgres = cursor.execute("SHOW server_version").fetchone()["server_version"]
    versions = identity["bcftools"] | {
        "python": platform.python_version(), "postgresql": postgres,
        "pysam_htslib": pysam.__samtools_version__, "platform": platform.platform(),
        "psycopg_libpq": psycopg.pq.version(), "psycopg_implementation": psycopg.pq.__impl__,
    } | {name: version(name) for name in ("alembic", "psycopg", "pysam", "SQLAlchemy")}
    with pysam.FastaFile(str(fasta_path)) as fasta, open_vcf(source_path) as source:
        contigs, reference_date = assembly_report(report_path, assembly, fasta)
        header, definitions = read_header(source, assembly, date)
        provenance = {
            "identity": identity, "source": source_metadata, "reference_files": ref_metadata,
            "reference_source_date": reference_date, "assembly": assembly, "derived_files": derived,
            "vcf_header": header, "vcf_info_definitions": definitions, "tools": versions,
            "started_at": now(),
        }
        result = database.load(
            db, identity=identity, provenance=provenance, assembly=assembly, source=source,
            definitions=definitions, contigs=contigs, fasta=fasta, fasta_path=fasta_path,
            selection=selection, scratch=cache, activate=activate,
            metrics={"stage_seconds": {"verify_inputs_and_reference": perf_counter() - start}},
        )
    result.update(provenance=provenance, invocation_seconds=perf_counter() - start)
    return result


def smoke(db, cache, manifest):
    with db_cursor(db) as (cursor, _):
        before = cursor.execute("SELECT release_id FROM active_release").fetchone()

    def audit(result):
        ident = result["release_id"]
        cache_path = cache / result["provenance"]["source"]["filename"]
        ref_path = cache / f"derived-{result['provenance']['reference_files']['fasta']['sha256']}" / "reference.fa"
        with db_cursor(db) as (cursor, _), pysam.FastaFile(str(ref_path)) as fasta:
            return audit_source(cursor, ident, cache_path, fasta)

    def state(expected):
        with db_cursor(db) as (cursor, pg):
            active = cursor.execute("SELECT * FROM active_release").fetchone()
            if active["release_id"] != expected:
                raise ValueError(f"active release should be {expected}: {active}")
            return {"pointer": active, "content": fingerprint(pg, expected)}

    october = ingest(db, cache, manifest, "october", "smoke", True)
    old = october["release_id"]
    october_state = state(old)
    november = ingest(db, cache, manifest, "november", "smoke", True)
    new = november["release_id"]
    november_state = state(new)
    repeat = ingest(db, cache, manifest, "november", "smoke", True)
    repeated_state = state(new)
    if not repeat["reused"] or repeated_state != november_state:
        raise ValueError("November rerun changed the snapshot or its active pointer")
    with db_cursor(db) as (cursor, _):
        delta = database.compare(cursor, old, new)
        database.pointer(cursor, rollback=True)
    rollback_state = state(old)
    if rollback_state["content"] != october_state["content"]:
        raise ValueError("October rollback content differs")
    with db_cursor(db) as (cursor, _):
        database.pointer(cursor, new)
    restored_state = state(new)
    if restored_state["content"] != november_state["content"]:
        raise ValueError("reactivated November content differs")
    if (delta["unchanged"] + delta["changed"] + delta["removed"] != october["metrics"]["accepted"]
            or delta["unchanged"] + delta["changed"] + delta["added"] != november["metrics"]["accepted"]):
        raise ValueError("snapshot diff counts do not reconcile")
    # The first-run provenance is already attached to November.
    del repeat["provenance"]
    return {
        "schema_version": 1, "completed_at": now(),
        "selection": {"rule": "first source records per chromosome before allele filtering",
                      "quotas": SMOKE, "chromosome_mapping": "assembly-report aliases"},
        "october": october, "november": november, "november_repeat": repeat,
        "source_audits": {"october": audit(october), "november": audit(november)},
        "snapshot_comparison": delta,
        "activation_sequence": {
            "initial_active_release": before["release_id"] if before else None,
            "october": october_state, "november": november_state, "repeat": repeated_state,
            "rollback": rollback_state, "reactivation": restored_state,
        },
    }


def json_ready(value):
    return json.loads(json.dumps(value, default=lambda x: x.isoformat()))


def main():
    parser = argparse.ArgumentParser(description="Verified ClinVar snapshot ingestion")
    parser.add_argument("--manifest", type=Path, default=Path("inputs.json"))
    parser.add_argument("--cache", type=Path, default=Path(".cache/inputs"))
    commands = parser.add_subparsers(dest="command", required=True)
    fetch = commands.add_parser("fetch-verify")
    fetch.add_argument("--report", type=Path)
    load = commands.add_parser("ingest")
    load.add_argument("source", choices=("october", "november"))
    load.add_argument("--scope", choices=("smoke", "full"), required=True)
    load.add_argument("--activate", action="store_true")
    load.add_argument("--report", type=Path)
    real = commands.add_parser("smoke")
    real.add_argument("--report", type=Path, required=True)
    commands.add_parser("list")
    match = commands.add_parser("match")
    match.add_argument("items", type=Path)
    match.add_argument("--report", type=Path)
    match.add_argument("--release-id")
    activate = commands.add_parser("activate")
    activate.add_argument("release_id")
    commands.add_parser("rollback")
    compare = commands.add_parser("compare")
    compare.add_argument("old_id")
    compare.add_argument("new_id")
    args = parser.parse_args()

    try:
        if args.command == "fetch-verify":
            result = fetch_all(args.cache, manifest_from(args.manifest))
        else:
            db = database.engine()
            try:
                result = run_database_command(args, db)
            finally:
                db.dispose()
        value = json_ready(result)
        if report := getattr(args, "report", None):
            write_json(report, value)
            print(f"wrote {report}")
        else:
            print(json.dumps(value, indent=2))
    except subprocess.CalledProcessError as error:
        parser.exit(1, f"gvap: subprocess failed: {error}\n{error.stderr or ''}\n")
    except (ValueError, OSError, KeyError, psycopg.Error, SQLAlchemyError) as error:
        parser.exit(1, f"gvap: {error}\n")


def run_database_command(args, db):
    if args.command == "ingest":
        return ingest(db, args.cache, manifest_from(args.manifest), args.source, args.scope, args.activate)
    if args.command == "smoke":
        return smoke(db, args.cache, manifest_from(args.manifest))
    if args.command == "match":
        from gvap.matching import match, verified

        with args.items.open("rb") as source:
            raw = source.read(32 * 1024 * 1024 + 1)
        if len(raw) > 32 * 1024 * 1024:
            raise ValueError("matching input exceeds 32 MiB")
        items = json.loads(raw)
        reference = verified(args.cache, manifest_from(args.manifest))
        with db_cursor(db) as (cursor, _):
            return match(cursor, reference, items, release_id=args.release_id)
    with db_cursor(db) as (cursor, _):
        if args.command == "list":
            return database.list_releases(cursor)
        if args.command == "activate":
            return database.pointer(cursor, args.release_id)
        if args.command == "rollback":
            return database.pointer(cursor, rollback=True)
        return database.compare(cursor, args.old_id, args.new_id)
