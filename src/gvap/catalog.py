"""Release-scoped search, metadata and record detail."""
import base64
import hashlib
import json
import re
from dataclasses import asdict, dataclass

from gvap.variants import Contig, alias_table


class Missing(LookupError):
    """A requested snapshot or record does not exist."""


RELEASE_ID = re.compile(r"[a-f0-9]{64}\Z")
IDENTIFIERS = {"variation_id", "allele_id", "rs"}
MAX_SPAN = 1_000_000
MAX_ORDINAL = 2**63 - 1


def resolve(cursor, requested=None):
    if requested is None:
        condition = "JOIN active_release a ON a.release_id = d.id AND a.singleton"
        params = ()
    else:
        if not RELEASE_ID.fullmatch(requested):
            raise ValueError("invalid release ID")
        condition = "WHERE d.id = %s"
        params = (requested,)
    connector = "AND" if requested is not None else "WHERE"
    row = cursor.execute(f"""
        SELECT d.id, d.scope, d.assembly, d.source_date, d.provenance, d.metrics
        FROM dataset_release d {condition} {connector} d.validated_at IS NOT NULL
    """, params).fetchone()
    if row is None:
        raise Missing("validated release unavailable")
    return row


def contigs_for(cursor, release):
    rows = cursor.execute("""
        SELECT accession, chromosome, length, aliases FROM reference_contig WHERE assembly = %s
    """, (release["assembly"],)).fetchall()
    return {
        row["chromosome"]: Contig(
            row["chromosome"], row["accession"], row["length"], tuple(row["aliases"])
        )
        for row in rows
    }


def metadata(release):
    provenance = release["provenance"]
    return {
        "release_id": release["id"], "source_date": release["source_date"], "scope": release["scope"],
        "assembly_accession": release["assembly"], "assembly": provenance.get("assembly"),
        "source": provenance.get("source"), "reference_files": provenance.get("reference_files"),
        "normalization_policy": provenance["identity"].get("policy") if "identity" in provenance else None,
        "supported_types": ["SNV", "insertion", "deletion"], "maximum_indel_bases": 50,
        "counts": {key: release["metrics"].get(key) for key in (
            "scanned", "selected", "accepted", "rejected", "distinct_alleles", "distinct_variation_ids"
        )},
    }


@dataclass(frozen=True)
class Search:
    kind: str
    value: str
    start: int | None = None
    end: int | None = None
    classification: str | None = None
    review_status: str | None = None
    limit: int = 25

    def __post_init__(self):
        if not (1 <= self.limit <= 100 and 1 <= len(self.value) <= 128):
            raise ValueError("invalid search value or page size")
        if any(value is not None and (not value or len(value) > 512 or "\0" in value)
               for value in (self.classification, self.review_status)):
            raise ValueError("invalid source annotation filter")
        if self.kind == "coordinate":
            if self.start is None or not 1 <= self.start <= 2**31 - 1:
                raise ValueError("coordinate search requires positive 1-based start")
            if self.end is not None and not self.start <= self.end < self.start + MAX_SPAN:
                raise ValueError("coordinate interval must be inclusive and at most 1,000,000 bases")
        elif self.start is not None or self.end is not None:
            raise ValueError("start and end require coordinate search")
        elif self.kind in IDENTIFIERS:
            value = self.value.lower().removeprefix("rs") if self.kind == "rs" else self.value
            if not re.fullmatch(r"[0-9]+", value):
                raise ValueError("identifier must be digits, with optional rs prefix for rs")
        elif self.kind != "gene" or "\0" in self.value:
            raise ValueError("unsupported search kind or value")

    def signature(self):
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()


def decode_page(token, query):
    try:
        if len(token) > 384:
            raise ValueError
        release_id, ordinal, signature = json.loads(base64.urlsafe_b64decode(token))
        if (not isinstance(release_id, str) or not RELEASE_ID.fullmatch(release_id)
                or type(ordinal) is not int or not 1 <= ordinal <= MAX_ORDINAL or signature != query.signature()):
            raise ValueError
        return release_id, ordinal
    except (ValueError, TypeError, UnicodeError, OverflowError):
        raise ValueError("invalid page cursor or changed search parameters") from None


def page_token(release_id, ordinal, query):
    return base64.urlsafe_b64encode(json.dumps([release_id, ordinal, query.signature()]).encode()).decode()


def search_statement(query, release_id, after=0, contig=None):
    params = {"release": release_id, "after": after, "limit": query.limit + 1, "value": query.value}
    if query.kind == "gene":
        candidate = """
            SELECT DISTINCT ordinal FROM record_gene
            WHERE release_id = %(release)s AND ordinal > %(after)s
              AND lower(source_symbol) = lower(%(value)s)
        """
    elif query.kind in IDENTIFIERS:
        params["kind"] = query.kind
        if query.kind == "rs":
            params["value"] = query.value.lower().removeprefix("rs")
        candidate = """
            SELECT ordinal FROM source_identifier
            WHERE release_id = %(release)s AND ordinal > %(after)s
              AND kind = %(kind)s AND value = %(value)s
        """
    else:
        params.update(contig=contig, start=query.start, end=query.end or query.start)
        candidate = """
            SELECT s.ordinal FROM normalized_variant n
            JOIN source_record s USING (release_id, contig, pos, ref, alt)
            WHERE n.release_id = %(release)s AND n.contig = %(contig)s
              AND n.pos BETWEEN %(start)s AND %(end)s AND s.ordinal > %(after)s
        """
    filters = []
    if query.classification is not None:
        params["classification"] = query.classification
        filters.append("""EXISTS (SELECT 1 FROM annotation a
            WHERE a.release_id = r.release_id AND a.ordinal = r.ordinal AND a.field = 'CLNSIG'
            AND (a.value = %(classification)s OR %(classification)s = ANY(string_to_array(a.value, '|'))))""")
    if query.review_status is not None:
        params["review"] = query.review_status
        filters.append("""EXISTS (SELECT 1 FROM annotation a
            WHERE a.release_id = r.release_id AND a.ordinal = r.ordinal
            AND a.field = 'CLNREVSTAT' AND a.value = %(review)s)""")
    checks = "".join(f" AND {condition}" for condition in filters)
    return f"""
        SELECT r.ordinal, r.original_id AS vcf_id, r.contig, r.pos, r.ref, r.alt
        FROM ({candidate}) AS candidates
        JOIN source_record r ON r.release_id = %(release)s AND r.ordinal = candidates.ordinal
        WHERE r.ordinal > %(after)s {checks}
        ORDER BY r.ordinal LIMIT %(limit)s
    """, params


def build_search(cursor, query, release_id=None, page=None):
    after = 0
    if page is not None:
        pinned_id, after = decode_page(page, query)
        if release_id is not None and release_id != pinned_id:
            raise ValueError("page cursor belongs to another release")
        release_id = pinned_id
    release = resolve(cursor, release_id)
    accession = None
    if query.kind == "coordinate":
        contig = alias_table(contigs_for(cursor, release)).get(query.value)
        if not contig or (query.end or query.start) > contig.length:
            raise ValueError("unsupported contig or out-of-bounds interval")
        accession = contig.accession
    return release["id"], *search_statement(query, release["id"], after, accession)


def search(cursor, query, release_id=None, page=None):
    ident, statement, params = build_search(cursor, query, release_id, page)
    rows = cursor.execute(statement, params, prepare=False).fetchall()
    hits = rows[:query.limit]
    for hit in hits:
        hit["record_id"] = f"{ident}:{hit['ordinal']}"
    token = page_token(ident, hits[-1]["ordinal"], query) if len(rows) > query.limit else None
    return {"release_id": ident, "hits": hits, "next_cursor": token}


def detail(cursor, record_id):
    ident, colon, ordinal = record_id.partition(":")
    if not colon or not re.fullmatch(r"[1-9][0-9]{0,18}", ordinal) or int(ordinal) > MAX_ORDINAL:
        raise ValueError("record_id must be a release ID and source ordinal separated by a colon")
    release = resolve(cursor, ident)
    key = ident, int(ordinal)
    row = cursor.execute("SELECT * FROM source_record WHERE release_id = %s AND ordinal = %s", key).fetchone()
    if row is None:
        raise Missing("source record unavailable")
    fields = {
        item["field"]: item["value"] for item in cursor.execute("""
            SELECT field, value FROM annotation WHERE release_id = %s AND ordinal = %s
        """, key)
    }
    identifiers = cursor.execute("""
        SELECT kind, value FROM source_identifier WHERE release_id = %s AND ordinal = %s ORDER BY kind, value
    """, key).fetchall()
    genes = cursor.execute("""
        SELECT gene_id, source_symbol FROM record_gene WHERE release_id = %s AND ordinal = %s
        ORDER BY gene_id, source_symbol
    """, key).fetchall()
    evidence = cursor.execute("""
        SELECT field, accession FROM evidence_link WHERE release_id = %s AND ordinal = %s
        ORDER BY field, accession
    """, key).fetchall()

    def subset(names):
        return {name: fields.get(name) for name in names.split()}

    return {
        "record_id": record_id, "source_ordinal": row["ordinal"],
        "original": {
            "contig": row["original_chrom"], "pos": row["original_pos"], "ref": row["original_ref"],
            "alt": row["original_alt"], "vcf_id": row["original_id"],
        },
        "normalized": {name: row[name] for name in ("contig", "pos", "ref", "alt")},
        "identifiers": identifiers, "genes": genes,
        "germline": subset("CLNSIG CLNREVSTAT CLNSIGCONF CLNSIGSCV"),
        "conditions": subset("CLNDN CLNDISDB"),
        "included_germline": subset("CLNSIGINCL CLNDNINCL CLNDISDBINCL"),
        "contributing_submission_accessions": evidence, "source_info": fields,
        "provenance": {
            "release_id": ident, "source": release["provenance"].get("source"), "scope": release["scope"],
            "source_date": release["source_date"], "assembly_accession": release["assembly"],
            "reference_files": release["provenance"].get("reference_files"),
            "info_definitions": {
                k: v for k, v in release["provenance"].get("vcf_info_definitions", {}).items() if k in fields
            },
        },
    }
