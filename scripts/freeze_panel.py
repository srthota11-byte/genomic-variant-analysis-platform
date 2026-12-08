"""Generate labels from raw NCBI alleles and direct edits in FASTA windows.

This program has no dependency on gvap, its database, or a VCF normalizer.
"""
import argparse
import gzip
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

import pysam

ACCESSION = "NC_000001.11"
DNA = re.compile(r"^[ACGT]+$")
ASSEMBLY = "GCF_000001405.40"
SEED = "early-chromosome-1-source-order-v1"


def rows(path):
    with gzip.open(path, "rt") as stream:
        for ordinal, line in enumerate((line for line in stream if not line.startswith("#")), 1):
            chrom, pos, identifier, ref, alt, *_ = line.split("\t")
            if chrom != "1":
                return
            yield int(pos), ref, alt, identifier, ordinal


def edit_shape(pos, ref, alt):
    if not DNA.fullmatch(ref) or not DNA.fullmatch(alt):
        return None
    while ref and alt and ref[-1] == alt[-1]:
        ref, alt = ref[:-1], alt[:-1]
    while ref and alt and ref[0] == alt[0]:
        ref, alt, pos = ref[1:], alt[1:], pos + 1
    if len(ref) == len(alt) == 1:
        return "snv", pos, ref, alt
    if bool(ref) != bool(alt) and max(len(ref), len(alt)) <= 50:
        return ("deletion" if ref else "insertion"), pos, ref, alt
    return None


def apply(seq, start, allele):
    position, ref, alt = allele[:3]
    n = position - start
    if n < 0 or n + len(ref) > len(seq) or seq[n:n+len(ref)] != ref:
        return None
    return seq[:n] + alt + seq[n+len(ref):]


def window(fasta, pos):
    start = pos - 40
    return start, fasta.fetch(ACCESSION, start - 1, pos + 40).upper()


def item(pos, ref, alt, contig="1", assembly=ASSEMBLY):
    return {"assembly": assembly, "contig": contig, "pos": pos, "ref": ref, "alt": alt}


def add(cases, category, query, status, method, **evidence):
    cases.append({
        "id": f"public-{len(cases)+1:02d}", "category": category, "input": query,
        "expected_status": status, "expected_ids": [], "verification": method, **evidence,
    })


def catalog_cases(source, fasta, version):
    cases = []
    targets = []
    chosen = Counter()
    quotas = {"exact_snv": 8, "exact_insertion": 4, "exact_deletion": 4,
              "shifted_insertion": 4, "shifted_deletion": 4}
    used = set()
    for row in rows(source):
        pos, ref, alt, identifier, ordinal = row
        shape = edit_shape(pos, ref, alt)
        if not shape or max(len(ref), len(alt)) > 12 or identifier in used:
            continue
        kind = shape[0]
        start, seq = window(fasta, pos)
        expected = apply(seq, start, row)
        if not DNA.fullmatch(seq) or expected is None:
            continue
        category = "exact_" + kind
        query = (pos, ref, alt)
        if chosen[category] >= quotas[category]:
            if kind == "snv":
                continue
            category = "shifted_" + kind
            if chosen[category] >= quotas[category]:
                continue
            alternatives = [
                (start + n, seq[n:n+len(ref)], expected[n:n+len(alt)])
                for n in range(1, len(seq) - max(len(ref), len(alt)) - 1)
                if start + n != pos and
                apply(seq, start, (start + n, seq[n:n+len(ref)], expected[n:n+len(alt)])) == expected
            ]
            if not alternatives or any(abs(a[0] - pos) > 32 for a in alternatives):
                continue
            query = min(alternatives)
        add(
            cases, category, item(*query, contig="chr1" if len(cases) % 2 else ACCESSION), "matched",
            "Apply input and source edits to the same unambiguous reference window. Scan chromosome 1 "
            "raw eligible edits within the flanked window and compare resulting sequences.",
            anchor_source={"ordinal": ordinal, "variation_id": identifier, "allele": row[:3]},
        )
        targets.append((cases[-1], start, seq, expected))
        used.add(identifier)
        chosen[category] += 1
        if chosen == quotas:
            break
    assert chosen == quotas, chosen

    # Four nearby distinct alternatives and four other misses are verified
    # against the entire source chromosome rather than assumed from absence
    # at the anchor row.
    for index, pinned in enumerate(c for c in cases if c["category"] == "exact_snv"):
        anchor = pinned["anchor_source"]
        _, pos, ref, alt = edit_shape(*anchor["allele"])
        if index >= 4:
            pos += 2237 + index * 2003
            ref = fasta.fetch(ACCESSION, pos - 1, pos).upper()
        alternative = next(base for base in "ACGT" if base not in (ref, alt))
        start, seq = window(fasta, pos)
        query = item(pos, ref, alternative)
        add(cases, "nearby_distinct" if index < 4 else "valid_miss", query, "valid_miss",
            "Check the reference and exhaust chromosome 1 raw records at the reduced SNV position; "
            "the input changes a different base choice or site from the anchor.", anchor_source=anchor)
        targets.append((cases[-1], start, seq, apply(seq, start, (pos, ref, alternative))))

    if version != "1.0.0":
        anchor = next(case["anchor_source"] for case in cases if case["category"] == "exact_snv")
        first_pos = anchor["allele"][0]
        for row in rows(source):
            pos, ref, alt, identifier, ordinal = row
            if pos > first_pos + 1000:
                break
            if identifier in used or not first_pos < pos or not (
                len(ref) == len(alt) == 1 and DNA.fullmatch(ref) and DNA.fullmatch(alt) and ref != alt
            ):
                continue
            start, seq = window(fasta, pos)
            expected = apply(seq, start, row)
            if expected is None:
                continue
            add(cases, "nearby_distinct_positive", item(pos, ref, alt), "matched",
                "Check that the two nearby source alleles have different positions and different edited "
                "sequences, and exhaust the raw source for equivalent alleles to the input.",
                anchor_source=anchor, nearby_source={"ordinal": ordinal, "variation_id": identifier, "allele": row[:3]})
            targets.append((cases[-1], start, seq, expected))
            if sum(case["category"] == "nearby_distinct_positive" for case in cases) == 4:
                break
        assert sum(case["category"] == "nearby_distinct_positive" for case in cases) == 4

    # This pass is deliberately independent of the database and matcher. An
    # equivalent allele in a short repeat must have a reduced start inside
    # the interval because the recorded window has unchanging outer flanks.
    bins = defaultdict(list)
    for case, start, seq, expected in targets:
        assert expected is not None
        last = start + len(seq) - 1
        for bucket in range(start // 100, last // 100 + 1):
            bins[bucket].append((case, start, seq, expected))
        case["window"] = {"contig": ACCESSION, "start": start, "end": last,
                          "reference": seq, "input_haplotype": expected, "equivalent_source_rows": []}

    for raw in rows(source):
        pos, ref, alt, identifier, ordinal = raw
        shape = edit_shape(pos, ref, alt)
        if not shape:
            continue
        _, reduced_pos, rr, aa = shape
        for case, start, seq, expected in bins[reduced_pos // 100]:
            if apply(seq, start, (reduced_pos, rr, aa)) != expected:
                continue
            # Validate full source REF independently even when VCF padding
            # extends past the stored comparison window.
            if fasta.fetch(ACCESSION, pos - 1, pos - 1 + len(ref)).upper() != ref:
                continue
            case["expected_ids"].append(identifier)
            case["window"]["equivalent_source_rows"].append(
                {"ordinal": ordinal, "variation_id": identifier, "allele": raw[:3],
                 "reduced_edit": [reduced_pos, rr, aa]}
            )

    for case, _, _, _ in targets:
        case["expected_ids"] = sorted(set(case["expected_ids"]))
        assert bool(case["expected_ids"]) == (case["expected_status"] == "matched"), case
        if case["category"].startswith("shifted"):
            q = case["input"]
            assert all(list(r["allele"]) != [q["pos"], q["ref"], q["alt"]]
                       for r in case["window"]["equivalent_source_rows"]), case
    return cases


def freeze(source, fasta_path, receipts, version):
    with pysam.FastaFile(str(fasta_path)) as fasta:
        cases = catalog_cases(source, fasta, version)
        good = (cases[0] if version == "1.0.0" else
                next(c for c in cases if c["category"] == "exact_snv" and len(c["input"]["ref"]) == 1))["input"]
        pos, ref = good["pos"], good["ref"]
        for base in sorted(set("ACGT") - {ref}):
            add(cases, "wrong_ref", {**good, "ref": base}, "ref_mismatch",
                "Pinned FASTA base differs from the input REF.", reference_base=ref)
        for build in ("GRCh37", "GCF_000001405.25"):
            add(cases, "wrong_assembly", {**good, "assembly": build}, "assembly_mismatch",
                "Input explicitly names an assembly different from the pinned snapshot.")
        for alt in ("<DEL>", "N", "A,C", ref, ref + "A"*51):
            add(cases, "unsupported", {**good, "alt": alt}, "unsupported",
                "Input has symbolic, ambiguous, multiallelic, no-op, or oversized ALT.", reference_base=ref)
        length = fasta.get_reference_length(ACCESSION)
        for boundary in (0, length + 1):
            add(cases, "outside_boundary", {**good, "pos": boundary}, "unsupported",
                "Position is outside the 1-based reference bounds.", contig_length=length)
        add(cases, "malformed", {**good, "pos": str(pos)}, "malformed", "Structured position is a string.")
        add(cases, "malformed", {k: v for k, v in good.items() if k != "assembly"}, "malformed",
            "Required assembly is absent.")
        add(cases, "unsupported", {**good, "contig": "MT"}, "unsupported",
            "Mitochondrial contig is outside the nuclear assembly policy.")
    synthetic = {
        "scope": "synthetic", "assembly_accession": ASSEMBLY, "contig": ACCESSION, "reference": "CAAAAAGTACGT",
        "raw_records": [[4, "A", "AA", "11"], [5, "A", "AA", "12"], [12, "T", "A", "13"]],
        "cases": [
            {"id": "fixture-01", "category": "multi_record", "input": item(3, "A", "AA"),
             "expected_status": "matched", "expected_ids": ["11", "12"],
             "verification": "Applying each insertion at positions 3, 4 and 5 gives CAAAAAAGTACGT."},
            {"id": "fixture-02", "category": "first_base", "input": item(1, "CA", "A"),
             "expected_status": "valid_miss", "expected_ids": [],
             "verification": "Right-anchored deletion gives AAAAAGTACGT. No fixture change produces it."},
            {"id": "fixture-03", "category": "last_base", "input": item(12, "T", "A"),
             "expected_status": "matched", "expected_ids": ["13"],
             "verification": "Allele is the last-base fixture record, producing CAAAAAGTACGA."},
            {"id": "fixture-04", "category": "boundary_ref_overrun", "input": item(12, "TA", "T"),
             "expected_status": "unsupported", "expected_ids": [],
             "verification": "Two REF bases beginning at the final base run past the contig length 12."},
        ],
    }
    return {"version": version, "selection": SEED, "public": {
        "scope": "full", "source": receipts["november"], "reference_fasta": receipts["fasta"],
        "assembly_report": receipts["report"], "cases": cases,
    }, "synthetic": synthetic}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", type=Path, default=Path(".cache/inputs"))
    parser.add_argument("--receipts", type=Path, default=Path("reports/verified-inputs.json"))
    parser.add_argument("--version", choices=("1.0.0", "1.1.0"), default="1.1.0")
    parser.add_argument("--output", type=Path, default=Path("benchmarks/matching-panel-v1.1.json"))
    args = parser.parse_args()
    if args.output.exists():
        parser.error("use a new panel file for a later version")
    receipts = json.loads(args.receipts.read_text())
    source = args.cache / receipts["november"]["filename"]
    fasta = args.cache / f"derived-{receipts['fasta']['sha256']}" / "reference.fa"
    for path, receipt in ((source, receipts["november"]), (args.cache / receipts["fasta"]["filename"], receipts["fasta"]),
                          (args.cache / receipts["report"]["filename"], receipts["report"])):
        with path.open("rb") as stream:
            assert hashlib.file_digest(stream, "sha256").hexdigest() == receipt["sha256"], path
    derived = json.loads((fasta.parent / "derived.json").read_text())
    with fasta.open("rb") as stream:
        assert hashlib.file_digest(stream, "sha256").hexdigest() == derived["fasta"]["sha256"]
    panel = freeze(source, fasta, receipts, args.version)
    panel["public"]["derived_reference"] = derived
    args.output.write_text(json.dumps(panel, indent=2) + "\n")
    print(f"Frozen {len(panel['public']['cases'])} public-source cases and {len(panel['synthetic']['cases'])} fixture cases")
