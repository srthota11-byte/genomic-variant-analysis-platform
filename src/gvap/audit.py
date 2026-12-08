"""Checks over committed snapshots and their pinned source files."""
import hashlib
import re

from gvap.variants import EVIDENCE, FIELDS, equivalent, open_vcf

# A bounded-memory fingerprint of every persisted release-scoped content table.
ORDERED = {
    "normalized_variant": 'contig COLLATE "C", pos, ref COLLATE "C", alt COLLATE "C"',
    "source_record": "ordinal",
    "record_gene": 'ordinal, gene_id COLLATE "C", source_symbol COLLATE "C"',
    "source_identifier": 'ordinal, kind COLLATE "C", value COLLATE "C"',
    "annotation": 'ordinal, field COLLATE "C"',
    "evidence_link": 'ordinal, field COLLATE "C", accession COLLATE "C"',
}


def fingerprint(connection, ident):
    summary = {}
    for table, order in ORDERED.items():
        digest = hashlib.sha256()
        count = 0
        with connection.cursor(f"fingerprint_{table}") as cursor:
            cursor.execute(f"""
                SELECT (to_jsonb(t) - 'release_id')::text FROM {table} t
                WHERE release_id = %s ORDER BY {order}
            """, (ident,))
            for count, (payload,) in enumerate(cursor, 1):
                digest.update(payload.encode() + b"\n")
        summary[table] = {"rows": count, "sha256": digest.hexdigest()}
    return summary


SAMPLE = """
WITH first_rows AS (
    SELECT r.ordinal, row_number() OVER (PARTITION BY contig ORDER BY ordinal) AS rank
    FROM source_record r WHERE release_id = %(id)s
), chosen AS (
    SELECT ordinal FROM first_rows WHERE rank <= 3
    UNION
    (SELECT ordinal FROM annotation WHERE release_id = %(id)s AND field = 'CLNSIGCONF'
     AND value NOT IN ('.', '') ORDER BY ordinal LIMIT 1)
    UNION
    (SELECT ordinal FROM evidence_link WHERE release_id = %(id)s AND field = 'CLNSIGSCV'
     ORDER BY ordinal LIMIT 1)
    UNION
    (SELECT ordinal FROM source_record WHERE release_id = %(id)s AND pos <> original_pos
     ORDER BY ordinal LIMIT 1)
)
SELECT r.*, coalesce(a.fields, '{}'::jsonb) AS fields,
       coalesce(e.links, '[]'::jsonb) AS evidence
FROM chosen JOIN source_record r USING (ordinal)
LEFT JOIN LATERAL (
    SELECT jsonb_object_agg(field, value) AS fields FROM annotation
    WHERE release_id = r.release_id AND ordinal = r.ordinal
) a ON true
LEFT JOIN LATERAL (
    SELECT jsonb_agg(jsonb_build_array(field, accession) ORDER BY field, accession) AS links
    FROM evidence_link WHERE release_id = r.release_id AND ordinal = r.ordinal
) e ON true
WHERE r.release_id = %(id)s ORDER BY r.ordinal
"""


def audit_source(cursor, ident, source_path, fasta, *, include_edit_types=False):
    statement = SAMPLE
    if include_edit_types:
        # The first row of each pure-edit type is independently reread from the VCF below.
        anchor = "    SELECT ordinal FROM first_rows WHERE rank <= 3"
        extra = "".join(f"""
    UNION
    (SELECT ordinal FROM source_record WHERE release_id = %(id)s AND {condition}
     ORDER BY ordinal LIMIT 1)"""
                        for condition in ("length(ref) = 1 AND length(alt) = 1",
                                          "length(ref) < length(alt)", "length(ref) > length(alt)",
                                          "(pos, ref, alt) IS DISTINCT FROM (original_pos, original_ref, original_alt)"))
        statement = statement.replace(anchor, anchor + extra)
    expected = {r["ordinal"]: r for r in cursor.execute(statement, {"id": ident}).fetchall()}
    audited = []
    if not expected:
        raise ValueError("audit could not select any accepted records")
    with open_vcf(source_path) as source:
        records = (line for line in source if not line.startswith("#"))
        for ordinal, line in enumerate(records, 1):
            row = expected.pop(ordinal, None)
            if row is None:
                continue
            chrom, pos_text, identifier, ref, alt, _, _, info = line.rstrip("\r\n").split("\t")
            pos = int(pos_text)
            original = (pos, ref, alt)
            normalized = row["pos"], row["ref"], row["alt"]
            fields = dict(pair.split("=", 1) for pair in info.split(";") if "=" in pair)
            retained = {key: fields[key] for key in fields.keys() & FIELDS}
            links = sorted([
                [key, accession] for key in EVIDENCE
                for accession in set(fields.get(key, "").split("|"))
                if re.fullmatch(r"SCV[0-9]+(?:\.[0-9]+)?", accession)
            ])
            if (
                (chrom, pos, identifier, ref, alt) != (
                    row["original_chrom"], row["original_pos"], row["original_id"],
                    row["original_ref"], row["original_alt"],
                )
                or retained != row["fields"] or links != row["evidence"]
                or any(fasta.fetch(row["contig"], p-1, p-1+len(r)).upper() != r
                       for p, r, _ in (original, normalized))
                or not equivalent(fasta, row["contig"], original, normalized)
            ):
                raise ValueError(f"source or reference audit failed at ordinal {ordinal}")
            audited.append({
                "ordinal": ordinal, "variation_id": identifier, "original_chrom": chrom,
                "original": original, "versioned_contig": row["contig"], "normalized": normalized,
                "fields": retained, "contributing_submission_accessions": links,
            })
            if not expected:
                break
    if expected:
        raise ValueError(f"source audit could not find ordinal {min(expected)}")
    return {
        "selection": ("First three accepted per chromosome, earliest conflict, germline SCV and positional shift"
                      + (", earliest SNV, insertion, deletion and any changed allele tuple" if include_edit_types else "")),
        "conflict_present": any(r["fields"].get("CLNSIGCONF") not in (None, "", ".") for r in audited),
        "germline_scv_present": any(
            key == "CLNSIGSCV" for r in audited for key, _ in r["contributing_submission_accessions"]
        ),
        "records": audited,
    }
