"""Transactional, set-based snapshot loading and active release management."""
import hashlib
import json
import os
from time import perf_counter

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from sqlalchemy import create_engine

from gvap.variants import stream_rows

STAGE = """
CREATE TEMP TABLE stage (
    ordinal bigint PRIMARY KEY, original_chrom text, original_pos integer,
    original_ref text, original_alt text, original_id text, contig text,
    pos integer, ref text, alt text, fields jsonb
) ON COMMIT DROP
"""

STAGE_GENES = r"""
CREATE TEMP TABLE stage_gene ON COMMIT DROP AS
SELECT DISTINCT ordinal, match[1] AS source_symbol, match[2] AS gene_id
FROM stage
CROSS JOIN LATERAL regexp_split_to_table(fields->>'GENEINFO', '[|]') AS pair
CROSS JOIN LATERAL regexp_matches(pair, '^([^:]+):([0-9]+)$') AS match
"""

INSERTS = (
    """
    INSERT INTO normalized_variant
    SELECT DISTINCT %(id)s, %(assembly)s, contig, pos, ref, alt FROM stage
    """,
    """
    INSERT INTO source_record
    SELECT %(id)s, ordinal, original_chrom, original_pos, original_ref, original_alt,
           original_id, contig, pos, ref, alt FROM stage
    """,
    """
    INSERT INTO annotation
    SELECT %(id)s, ordinal, key, value FROM stage CROSS JOIN LATERAL jsonb_each_text(fields)
    """,
    """
    INSERT INTO gene
    SELECT DISTINCT gene_id, source_symbol FROM stage_gene ORDER BY gene_id, source_symbol
    ON CONFLICT DO NOTHING
    """,
    """
    INSERT INTO record_gene
    SELECT %(id)s, ordinal, gene_id, source_symbol FROM stage_gene
    """,
    """
    INSERT INTO source_identifier
    SELECT %(id)s, ordinal, kind, token
    FROM stage CROSS JOIN LATERAL (VALUES
        ('variation_id', original_id, ';'),
        ('allele_id', fields->>'ALLELEID', ','),
        ('rs', fields->>'RS', '[,|]')
    ) AS ids(kind, raw, delimiter)
    CROSS JOIN LATERAL regexp_split_to_table(raw, delimiter) AS token
    WHERE token ~ '^[0-9]+$'
    ON CONFLICT DO NOTHING
    """,
    """
    INSERT INTO evidence_link
    SELECT %(id)s, ordinal, field, accession
    FROM annotation CROSS JOIN LATERAL regexp_split_to_table(value, '[|]') AS accession
    WHERE release_id = %(id)s AND field IN ('CLNSIGSCV', 'ONCSCV', 'SCISCV')
      AND accession ~ '^SCV[0-9]+([.][0-9]+)?$'
    ON CONFLICT DO NOTHING
    """,
)

COUNTS = """
SELECT
    (SELECT count(*) FROM source_record WHERE release_id = %(id)s) AS accepted,
    (SELECT count(*) FROM normalized_variant WHERE release_id = %(id)s) AS distinct_alleles,
    (SELECT count(DISTINCT value) FROM source_identifier
        WHERE release_id = %(id)s AND kind = 'variation_id') AS distinct_variation_ids,
    (SELECT count(*) FROM evidence_link WHERE release_id = %(id)s
        AND field = 'CLNSIGSCV') AS contributing_germline_scv_links,
    (SELECT count(*) FROM annotation WHERE release_id = %(id)s
        AND field = 'CLNSIGCONF' AND value NOT IN ('.', '')) AS germline_conflict_rows,
    pg_database_size(current_database()) AS database_bytes
"""


def engine(**options):
    return create_engine(os.environ["GVAP_DATABASE_URL"], **options)


def release_id(identity):
    return hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def pointer(cursor, target=None, rollback=False):
    # Also serialize the first activation, when there is no pointer row to lock.
    cursor.execute("SELECT pg_advisory_xact_lock(369414541)")
    current = cursor.execute("SELECT * FROM active_release").fetchone()
    if rollback:
        if not current or not current["previous_id"]:
            raise ValueError("there is no previous release to activate")
        target = current["previous_id"]
    validated = cursor.execute(
        "SELECT 1 FROM dataset_release WHERE id = %s AND validated_at IS NOT NULL", (target,)
    ).fetchone()
    if not validated:
        raise ValueError(f"release is absent or unvalidated: {target}")
    if current and current["release_id"] == target:
        return current
    previous = current["release_id"] if current else None
    return cursor.execute("""
        INSERT INTO active_release (singleton, release_id, previous_id)
        VALUES (true, %s, %s)
        ON CONFLICT (singleton) DO UPDATE SET release_id = excluded.release_id,
            previous_id = excluded.previous_id, changed_at = clock_timestamp()
        RETURNING *
    """, (target, previous)).fetchone()


def reference(cursor, assembly, contigs):
    args = assembly["accession"], assembly["name"]
    cursor.execute("INSERT INTO reference_assembly VALUES (%s, %s) ON CONFLICT DO NOTHING", args)
    stored = cursor.execute("SELECT name FROM reference_assembly WHERE accession = %s", args[:1]).fetchone()
    if stored["name"] != args[1]:
        raise ValueError("existing reference assembly metadata differs")
    for accession, c in sorted((c.accession, c) for c in contigs.values()):
        args = assembly["accession"], accession, c.chromosome, c.length, list(c.aliases)
        cursor.execute("INSERT INTO reference_contig VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING", args)
        stored = cursor.execute("""
            SELECT chromosome, length, aliases FROM reference_contig
            WHERE assembly = %s AND accession = %s
        """, args[:2]).fetchone()
        if not stored or tuple(stored.values()) != args[2:]:
            raise ValueError(f"existing reference contig metadata differs: {accession}")


def load(db, *, identity, provenance, assembly, source, definitions, contigs, fasta,
         fasta_path, selection, scratch, metrics, activate, check=None):
    ident = release_id(identity)
    params = {"id": ident, "assembly": assembly["accession"]}
    with db.begin() as connection, connection.connection.driver_connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (ident,))
        existing = cursor.execute("SELECT metrics FROM dataset_release WHERE id = %s AND validated_at IS NOT NULL",
                                  (ident,)).fetchone()
        if existing:
            counts = cursor.execute(COUNTS, params).fetchone()
            for key, count in counts.items():
                if key != "database_bytes" and existing["metrics"][key] != count:
                    raise ValueError(f"stored release count mismatch: {key}")
            return {"release_id": ident, "reused": True, "metrics": existing["metrics"],
                    "observed_counts": counts, "active": pointer(cursor, ident) if activate else None}

        reference(cursor, assembly, contigs)
        cursor.execute("""
            INSERT INTO dataset_release (id, assembly, scope, source_date, provenance)
            VALUES (%s, %s, %s, %s, %s)
        """, (ident, params["assembly"], identity["scope"], identity["source_date"], Jsonb(provenance)))
        cursor.execute(STAGE)
        with cursor.copy("COPY stage FROM STDIN") as copy:
            def emit(record, contig, normalized):
                copy.write_row((
                    record.ordinal, record.chrom, int(record.pos), record.ref, record.alt,
                    record.identifier, contig.accession, *normalized, Jsonb(record.fields(definitions)),
                ))

            scanned, by_chrom, timings = stream_rows(
                source, contigs, fasta, fasta_path, selection, emit, scratch
            )
        start = perf_counter()
        cursor.execute(STAGE_GENES)
        for statement in INSERTS:
            cursor.execute(statement, params)
        timings["database_insert"] = perf_counter() - start
        start = perf_counter()
        counts = cursor.execute(COUNTS, params).fetchone()
        selected = sum(c["selected"] for c in by_chrom.values())
        accepted = sum(c["accepted"] for c in by_chrom.values())
        rejected = {}
        for chrom in by_chrom.values():
            if chrom["selected"] != chrom["accepted"] + sum(chrom["rejected"].values()):
                raise ValueError("chromosome counts do not reconcile")
            for reason, count in chrom["rejected"].items():
                rejected[reason] = rejected.get(reason, 0) + count
        if counts["accepted"] != accepted or scanned < selected or not accepted or not counts["distinct_alleles"]:
            raise ValueError("snapshot contains no supported alleles or counts do not reconcile")
        if check:
            check(cursor, ident)
        timings["database_validation"] = perf_counter() - start
        metrics.update(counts, scanned=scanned, selected=selected, by_chrom=by_chrom, rejected=rejected)
        metrics["stage_seconds"].update(timings)
        metrics["stage_rows_per_second"] = {
            stage: round(rows / seconds, 2)
            for stage, rows in {
                "scan_and_prefilter": scanned, "normalization": accepted,
                "revalidation_and_copy": accepted, "database_insert": accepted,
                "database_validation": accepted,
            }.items()
            if (seconds := timings[stage]) > 0
        }
        cursor.execute("""
            UPDATE dataset_release SET validated_at = clock_timestamp(), metrics = %s WHERE id = %s
        """, (Jsonb(metrics), ident))
        return {"release_id": ident, "reused": False, "metrics": metrics,
                "active": pointer(cursor, ident) if activate else None}


def list_releases(cursor):
    return cursor.execute("""
        SELECT d.id, d.source_date, d.scope, d.validated_at,
               metrics->'accepted' AS accepted, metrics->'distinct_alleles' AS distinct_alleles,
               coalesce(d.id = a.release_id, false) AS active,
               coalesce(d.id = a.previous_id, false) AS previous
        FROM dataset_release d LEFT JOIN active_release a ON a.singleton
        ORDER BY d.source_date, d.scope, d.id
    """).fetchall()


COMPARE = """
WITH items AS (
    SELECT r.release_id, r.ordinal,
           CASE WHEN r.original_id ~ '^[0-9]+(;[0-9]+)*$'
                THEN jsonb_build_array('variation', r.original_id)
                ELSE jsonb_build_array('original', r.original_chrom, r.original_pos,
                                       r.original_ref, r.original_alt, r.original_id) END AS identity,
           jsonb_build_array(r.original_chrom, r.original_pos, r.original_ref, r.original_alt,
                             r.contig, r.pos, r.ref, r.alt, r.original_id,
                             coalesce(a.fields, '{}'::jsonb)) AS content
    FROM source_record r
    LEFT JOIN (
        SELECT release_id, ordinal, jsonb_object_agg(field, value) AS fields
        FROM annotation WHERE release_id IN (%(old)s, %(new)s) GROUP BY release_id, ordinal
    ) a USING (release_id, ordinal)
    WHERE r.release_id IN (%(old)s, %(new)s)
), exact AS (
    SELECT identity, content, count(*) FILTER (WHERE release_id = %(old)s) AS old,
           count(*) FILTER (WHERE release_id = %(new)s) AS new
    FROM items GROUP BY identity, content
), unmatched AS (
    SELECT identity, sum(greatest(old-new, 0)) AS old, sum(greatest(new-old, 0)) AS new,
           sum(least(old, new)) AS same FROM exact GROUP BY identity
)
SELECT coalesce(sum(greatest(new-old, 0)), 0)::bigint AS added,
       coalesce(sum(greatest(old-new, 0)), 0)::bigint AS removed,
       coalesce(sum(least(old, new)), 0)::bigint AS changed,
       coalesce(sum(same), 0)::bigint AS unchanged
FROM unmatched
"""


def compare(cursor, old, new):
    for ident in (old, new):
        if not cursor.execute("SELECT 1 FROM dataset_release WHERE id = %s AND validated_at IS NOT NULL",
                              (ident,)).fetchone():
            raise ValueError(f"release is absent or unvalidated: {ident}")
    return cursor.execute(COMPARE, {"old": old, "new": new}).fetchone()
