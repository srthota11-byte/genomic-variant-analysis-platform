"""Local batch matching through the Phase 1 reference and normalization policy."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import pysam

from gvap import catalog, variants

MAX_BATCH = 10_000
MAX_ALLELE_TEXT = 10_000


@dataclass(frozen=True)
class Reference:
    path: Path
    scratch: Path
    hashes: dict


def verified(cache, manifest):
    from gvap.cli import verified_reference

    path, report, metadata, _ = verified_reference(cache, manifest)
    variants.tool_versions()
    with pysam.FastaFile(str(path)) as fasta:
        variants.assembly_report(report, manifest["assembly"], fasta)
    return Reference(path, cache, {key: value["sha256"] for key, value in metadata.items()})


def classify(item, release, aliases, fasta):
    if (not isinstance(item, dict) or set(item) != {"assembly", "contig", "pos", "ref", "alt"}
            or type(item["pos"]) is not int
            or any(not isinstance(item[key], str) or not item[key] or "\0" in item[key]
                   for key in ("assembly", "contig", "ref", "alt"))):
        return "malformed", "expected_assembly_contig_pos_ref_alt", None
    provenance = release["provenance"].get("assembly", {})
    builds = {release["assembly"], provenance.get("name"), provenance.get("vcf_reference")}
    if item["assembly"] not in builds:
        return "assembly_mismatch", "contradictory_assembly", None
    if len(item["ref"]) > MAX_ALLELE_TEXT or len(item["alt"]) > MAX_ALLELE_TEXT:
        return "unsupported", "input_allele_length_limit", None
    contig = aliases.get(item["contig"])
    raw_pos = str(item["pos"])
    reason = variants.reject(fasta, contig, raw_pos, item["ref"], item["alt"])
    if reason:
        return ("ref_mismatch" if reason == "ref_mismatch" else "unsupported"), reason, None
    return None, None, contig


def lookup(cursor, release, keys, contigs, mode):
    # Arrays carry the stable 1-based item index through lookup. Normalized
    # lookups can use the covering allele join index once it is installed.
    if mode == "normalized":
        where = "r.pos = q.pos AND r.ref = q.ref AND r.alt = q.alt"
        join = f"""
            JOIN LATERAL (
                SELECT r.ordinal FROM source_record r
                WHERE r.release_id = %(release)s AND r.contig = q.contig AND {where} OFFSET 0
            ) hit ON true
        """
    else:
        join = """
            JOIN source_record hit ON hit.release_id = %(release)s AND hit.contig = q.contig
               AND hit.original_pos = q.pos AND hit.original_ref = q.ref AND hit.original_alt = q.alt
               AND hit.original_chrom = ANY(q.aliases)
        """
    params = {"release": release, "keys": list(keys)}
    params.update(zip(("contig", "pos", "ref", "alt"), map(list, zip(*keys.values())), strict=True))
    aliases = {c.accession: c.aliases for c in contigs.values()}
    params["aliases"] = ["|".join(aliases[accession]) for accession in params["contig"]]
    return cursor.execute(f"""
        SELECT q.item, hit.ordinal, i.value AS variation_id
        FROM (
            SELECT item, contig, pos, ref, alt, string_to_array(alias_list, '|') AS aliases
            FROM unnest(%(keys)s::int[], %(contig)s::text[], %(pos)s::int[], %(ref)s::text[],
                        %(alt)s::text[], %(aliases)s::text[]) u(item, contig, pos, ref, alt, alias_list)
        ) q
        {join}
        LEFT JOIN source_identifier i ON i.release_id = %(release)s AND i.ordinal = hit.ordinal
            AND i.kind = 'variation_id'
        ORDER BY q.item, hit.ordinal, i.value
    """, params)


def match(cursor, reference, items, mode="normalized", release_id=None, *, snapshot=None, contigs=None,
          remaining=None):
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_BATCH:
        raise ValueError(f"batch must be an array of 1 to {MAX_BATCH} structured alleles")
    if mode not in ("normalized", "exact"):
        raise ValueError("unknown matcher")
    started = perf_counter()
    release = snapshot if snapshot is not None else catalog.resolve(cursor, release_id)
    source_hashes = release["provenance"].get("identity", {}).get("reference_sha256")
    if release["scope"] != "test" and source_hashes != reference.hashes:
        raise ValueError("verified reference digests do not match the release")
    if contigs is None:
        contigs = catalog.contigs_for(cursor, release)
    aliases = variants.alias_table(contigs)
    results = []
    pending = []
    timings = Counter()
    lookup_keys = {}
    with pysam.FastaFile(str(reference.path)) as fasta:
        for ordinal, item in enumerate(items, 1):
            if remaining is not None:
                remaining()
            status, reason, contig = classify(item, release, aliases, fasta)
            results.append({"item": ordinal, "status": status or "valid_miss", "reason": reason, "matches": []})
            if status:
                continue
            if mode == "exact":
                lookup_keys[ordinal] = (contig.accession, item["pos"], item["ref"], item["alt"])
            else:
                record = variants.Record(ordinal, item["contig"], str(item["pos"]), ".", item["ref"], item["alt"], ".")
                pending.append((record, contig))
        timings["validation"] = perf_counter() - started
        if pending:
            def emit(record, contig, key):
                lookup_keys[record.ordinal] = (contig.accession, *key)
                pos, ref, alt = key
                results[record.ordinal - 1]["normalized"] = {"contig": contig.accession, "pos": pos, "ref": ref, "alt": alt}

            start = perf_counter()
            with TemporaryDirectory(dir=reference.scratch) as scratch:
                variants.normalize_batch(
                    pending, contigs, fasta, reference.path, Path(scratch), emit, timings, remaining=remaining,
                )
            timings["normalization_and_revalidation"] = perf_counter() - start

    matches = defaultdict(dict)
    start = perf_counter()
    if lookup_keys:
        for row in lookup(cursor, release["id"], lookup_keys, contigs, mode):
            if remaining is not None:
                remaining()
            ids = matches[row["item"]].setdefault(row["ordinal"], [])
            if row["variation_id"] is not None:
                ids.append(row["variation_id"])
    for index, records in matches.items():
        results[index - 1].update(status="matched", matches=[
            {"record_id": f"{release['id']}:{ordinal}", "variation_ids": ids}
            for ordinal, ids in records.items()
        ])
    timings["lookup_and_assembly"] = perf_counter() - start
    return {
        "release_id": release["id"], "scope": release["scope"], "matcher": mode, "results": results,
        "seconds": {**timings, "total": perf_counter() - started},
    }
