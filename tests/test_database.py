import hashlib
import io
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import psycopg
import pysam
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import make_url

from conftest import ASSEMBLY, DATE, row, vcf
from gvap import database
from gvap.audit import fingerprint
from gvap.cli import db_cursor
from gvap.variants import assembly_report, read_header, tool_versions

NEW_DATE = "2026-11-01"
OLD = vcf(
    row(4, 11, "A", "AA", "ALLELEID=111;RS=123,456;GENEINFO=GENE:9|OTHER:18;"
        "CLNSIG=Conflicting_classifications_of_pathogenicity;CLNSIGCONF=Benign(2)|Pathogenic(1);"
        "CLNSIGSCV=SCV123.1|SCV456;CLNDN=not_provided;ONC=Benign"),
    row(5, 12, "A", "AA", "CLNSIGINCL=991:Pathogenic"),
    row(2, 13, "T", "G"),   # REF mismatch
    row(8, 14, "T", "TC,C"),
)
NEW = vcf(
    row(4, 11, "A", "AA", "CLNSIG=Benign;CLNSIGSCV=SCV456;CLNDN=not_provided"),
    row(7, 15, "G", "C"),
    date=NEW_DATE,
)


@pytest.fixture
def db(monkeypatch):
    url = os.environ.get("GVAP_TEST_DATABASE_URL")
    if not url:
        pytest.skip("set GVAP_TEST_DATABASE_URL to an empty disposable PostgreSQL database")
    assert make_url(url).database
    monkeypatch.setenv("GVAP_DATABASE_URL", url)
    db = database.engine()
    with db_cursor(db) as (cursor, _):
        assert not cursor.execute("""
            SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()
        """).fetchall(), "integration test requires an empty disposable database"
    config = Config("alembic.ini")
    command.upgrade(config, "head")
    try:
        yield db
    finally:
        command.downgrade(config, "base")
        with db_cursor(db) as (cursor, _):
            cursor.execute("DROP TABLE alembic_version")
        db.dispose()


def load_text(db, tmp_path, reference_files, text, date, activate=False, check=None):
    identity = {"scope": "test", "source_date": date, "source_sha256": hashlib.sha256(text.encode()).hexdigest()}
    fasta_path, report = reference_files
    with pysam.FastaFile(str(fasta_path)) as fasta, io.StringIO(text) as source:
        contigs, _ = assembly_report(report, ASSEMBLY, fasta, ("1",))
        _, definitions = read_header(source, ASSEMBLY, date)
        return database.load(
            db, identity=identity, provenance=identity, assembly=ASSEMBLY, source=source,
            definitions=definitions, contigs=contigs, fasta=fasta, fasta_path=fasta_path,
            selection=None, scratch=tmp_path, metrics={"stage_seconds": {}},
            activate=activate, check=check,
        )


def test_snapshot_integrity_refresh_rollback_and_retry(db, tmp_path, reference_files):
    tool_versions()
    old_result = load_text(db, tmp_path, reference_files, OLD, DATE, activate=True)
    old = old_result["release_id"]
    counts = old_result["metrics"]
    assert (counts["accepted"], counts["distinct_alleles"], counts["distinct_variation_ids"]) == (2, 1, 2)
    assert counts["rejected"] == {"ref_mismatch": 1, "multiallelic": 1}
    with db_cursor(db) as (cursor, pg):
        old_content = fingerprint(pg, old)
        assert cursor.execute("SELECT ordinal, value FROM source_identifier WHERE kind='variation_id' ORDER BY ordinal"
                              ).fetchall() == [{"ordinal": 1, "value": "11"}, {"ordinal": 2, "value": "12"}]
        assert cursor.execute("SELECT kind, value FROM source_identifier WHERE kind <> 'variation_id' ORDER BY value"
                              ).fetchall() == [{"kind": "allele_id", "value": "111"},
                                               {"kind": "rs", "value": "123"}, {"kind": "rs", "value": "456"}]
        assert cursor.execute("SELECT gene_id, source_symbol FROM record_gene ORDER BY source_symbol").fetchall() == [
            {"gene_id": "9", "source_symbol": "GENE"}, {"gene_id": "18", "source_symbol": "OTHER"},
        ]
        assert cursor.execute("SELECT ordinal, accession FROM evidence_link ORDER BY accession").fetchall() == [
            {"ordinal": 1, "accession": "SCV123.1"}, {"ordinal": 1, "accession": "SCV456"},
        ]
        assert cursor.execute("SELECT field, value FROM annotation WHERE ordinal = 2").fetchall() == [
            {"field": "CLNSIGINCL", "value": "991:Pathogenic"},
        ]
    for broken, expected in (
        (vcf(row(7, 999, "G", "C"), build="GRCh37"), "manifest"),
        (vcf(row(7, 999, "C", "A")), "no supported alleles"),
        (vcf(row(7, 999, "G", "A,C")), "no supported alleles"),
    ):
        with pytest.raises(ValueError, match=expected):
            load_text(db, tmp_path, reference_files, broken, DATE, activate=True)

    def fail(cursor, ident):
        assert cursor.execute("SELECT count(*) AS n FROM source_record WHERE release_id=%s",
                              (ident,)).fetchone()["n"] == 2
        raise ValueError("forced validation failure")

    with pytest.raises(ValueError, match="forced validation failure"):
        load_text(db, tmp_path, reference_files, NEW, NEW_DATE, activate=True, check=fail)
    with db_cursor(db) as (cursor, pg):
        assert [r["id"] for r in database.list_releases(cursor)] == [old]
        assert cursor.execute("SELECT release_id FROM active_release").fetchone()["release_id"] == old
        assert fingerprint(pg, old) == old_content
    new_result = load_text(db, tmp_path, reference_files, NEW, NEW_DATE, activate=True)
    new = new_result["release_id"]
    with db_cursor(db) as (cursor, pg):
        assert database.compare(cursor, old, new) == {"added": 1, "removed": 1, "changed": 1, "unchanged": 0}
        new_content = fingerprint(pg, new)
        assert new_content != old_content
        assert database.pointer(cursor, rollback=True)["release_id"] == old
        assert fingerprint(pg, old) == old_content
        assert database.pointer(cursor, new)["release_id"] == new
    rerun = load_text(db, tmp_path, reference_files, NEW, NEW_DATE, activate=True)
    assert rerun["reused"] and rerun["metrics"] == new_result["metrics"]
    with db_cursor(db) as (cursor, pg):
        assert fingerprint(pg, new) == new_content
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            with pg.transaction():
                cursor.execute("""
                    INSERT INTO normalized_variant VALUES
                    (%s, 'GCF_000001405.40', 'NC_000001.11', 1, 'CA', 'C')
                """, (old,))
                cursor.execute("""
                    INSERT INTO source_record VALUES
                    (%s, 999, '1', 1, 'CA', 'C', '15', 'NC_000001.11', 1, 'CA', 'C')
                """, (new,))
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            with pg.transaction():
                cursor.execute("""
                    INSERT INTO evidence_link VALUES (%s, 2, 'CLNSIGSCV', 'SCV999')
                """, (new,))
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            with pg.transaction():
                cursor.execute("INSERT INTO record_gene VALUES (%s, 999, '9', 'GENE')", (old,))
        with pytest.raises(psycopg.errors.UniqueViolation):
            with pg.transaction():
                cursor.execute("""
                    INSERT INTO normalized_variant SELECT * FROM normalized_variant WHERE release_id=%s
                """, (old,))


def test_two_competing_loads_of_same_identity(db, tmp_path, reference_files):
    gate = Barrier(2)
    first_validating = Event()
    let_first_commit = Event()

    def check(cursor, ident):
        first_validating.set()
        assert let_first_commit.wait(timeout=15)

    def worker():
        gate.wait(timeout=15)
        return load_text(db, tmp_path, reference_files, OLD, DATE, activate=True, check=check)

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(worker) for _ in range(2)]
        try:
            assert first_validating.wait(timeout=10)
            # One load holds the identity lock until validation is allowed to finish.
            for _ in range(50):
                with db_cursor(db) as (cursor, _):
                    waiting = cursor.execute("""
                        SELECT count(*) AS n FROM pg_locks
                        WHERE locktype='advisory' AND NOT granted AND database =
                           (SELECT oid FROM pg_database WHERE datname=current_database())
                    """).fetchone()["n"]
                if waiting:
                    break
                Event().wait(0.05)
            assert waiting == 1
        finally:
            let_first_commit.set()
        results = [job.result(timeout=15) for job in jobs]
    assert {r["release_id"] for r in results} == {results[0]["release_id"]}
    assert sorted(r["reused"] for r in results) == [False, True]
    with db_cursor(db) as (cursor, _):
        assert len(database.list_releases(cursor)) == 1
