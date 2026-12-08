"""Stream ClinVar text so the source INFO encoding survives ingestion."""
import gzip
import re
import subprocess
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

CHROMS = tuple(map(str, range(1, 23))) + ("X", "Y")
SMOKE = {"1": 10_000, "17": 10_000, "X": 10_000}
BCFTOOLS_VERSION = "1.25"
POLICY = "clinvar-grch38-primary-snv-indel50-v1"
FIELDS = frozenset("""
    ALLELEID RS GENEINFO CLNSIG CLNREVSTAT CLNSIGCONF CLNDN CLNDISDB CLNHGVS
    CLNSIGSCV CLNSIGINCL CLNDNINCL CLNDISDBINCL ONC ONCINCL ONCCONF
    ONCREVSTAT ONCSCV ONCDN ONCDISDB ONCDNINCL ONCDISDBINCL SCI SCIINCL
    SCIREVSTAT SCISCV SCIDN SCIDISDB SCIDNINCL SCIDISDBINCL
""".split())
EVIDENCE = ("CLNSIGSCV", "ONCSCV", "SCISCV")
COLUMNS = "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO"
DNA = re.compile(r"[ACGT]+\Z")
INFO = re.compile(r"^##INFO=<ID=([^,]+),")
VERSIONED = re.compile(r"NC_[0-9]+\.[0-9]+\Z")


@dataclass(frozen=True)
class Contig:
    chromosome: str
    accession: str
    length: int
    aliases: tuple[str, ...]


@dataclass(frozen=True)
class Record:
    ordinal: int
    chrom: str
    pos: str
    identifier: str
    ref: str
    alt: str
    info: str

    @classmethod
    def read(cls, ordinal, line):
        columns = line.rstrip("\r\n").split("\t")
        if len(columns) != 8:
            raise ValueError(f"unexpected VCF columns at source ordinal {ordinal}")
        return cls(ordinal, *columns[:5], columns[7])

    def fields(self, definitions):
        result = {}
        for entry in self.info.split(";"):
            key, separator, value = entry.partition("=")
            if key in FIELDS:
                if key in result or key not in definitions or not separator:
                    raise ValueError(f"invalid INFO {key} at source ordinal {self.ordinal}")
                result[key] = value
        return result


def assembly_report(path, expected, fasta, chromosomes=CHROMS):
    headers = {}
    contigs = {}
    expected_index = {}
    for line in path.read_text().splitlines():
        if line.startswith("#"):
            key, separator, value = line[1:].partition(":")
            if separator:
                headers[key.strip()] = value.strip()
            continue
        if not line:
            continue
        name, role, chrom, molecule, genbank, _, accession, unit, length, ucsc = line.split("\t")
        length = int(length)
        if accession != "na":
            if accession in expected_index or length <= 0:
                raise ValueError(f"invalid FASTA index metadata for {accession}")
            expected_index[accession] = length
        if (role, molecule, unit) != ("assembled-molecule", "Chromosome", "Primary Assembly"):
            continue
        if chrom not in chromosomes:
            continue
        if chrom in contigs or not VERSIONED.fullmatch(accession):
            raise ValueError(f"invalid assembly report or FASTA index for {chrom}")
        aliases = tuple(sorted({name, chrom, genbank, accession, ucsc} - {"na", ""}))
        contigs[chrom] = Contig(chrom, accession, length, aliases)
    if (headers.get("Assembly name"), headers.get("RefSeq assembly accession")) != (
        expected["name"], expected["accession"]
    ) or set(contigs) != set(chromosomes):
        raise ValueError("assembly report does not match the expected nuclear assembly")
    observed_index = dict(zip(fasta.references, fasta.lengths, strict=True))
    if observed_index != expected_index or len(observed_index) != len(fasta.references):
        differences = sorted(k for k in expected_index.keys() | observed_index.keys()
                             if expected_index.get(k) != observed_index.get(k))
        raise ValueError(f"FASTA index differs from assembly report: {differences[:10]}")
    return contigs, headers.get("Date")


def alias_table(contigs):
    aliases = {}
    for contig in contigs.values():
        for alias in contig.aliases:
            if alias in aliases:
                raise ValueError(f"duplicate assembly alias {alias}")
            aliases[alias] = contig
    return aliases


def read_header(source, expected, date):
    lines = []
    meta = {}
    definitions = {}
    for line in source:
        line = line.rstrip("\r\n")
        if not line.startswith("#"):
            break
        lines.append(line)
        if line == COLUMNS:
            break
        if match := INFO.match(line):
            key = match[1]
            if key in definitions:
                raise ValueError(f"duplicate INFO definition: {key}")
            definitions[key] = line
        if line.startswith(("##source=", "##reference=", "##fileformat=", "##fileDate=")):
            key, value = line[2:].split("=", 1)
            if key in meta:
                raise ValueError(f"duplicate VCF header key: {key}")
            meta[key] = value
    if (not lines or lines[-1] != COLUMNS or not lines[0].startswith("##fileformat=VCFv4.")
            or meta.get("source") != expected["vcf_source"]
            or meta.get("reference") != expected["vcf_reference"] or meta.get("fileDate") != date
            or '##ID=<Description="ClinVar Variation ID">' not in lines):
        raise ValueError("VCF source, reference, date, ID or column header does not match manifest")
    return lines, definitions


def edit_reason(ref, alt):
    # Remove common prefix then a non-overlapping common suffix.
    start = 0
    while start < min(len(ref), len(alt)) and ref[start] == alt[start]:
        start += 1
    end = 0
    while end < min(len(ref), len(alt)) - start and ref[-1-end] == alt[-1-end]:
        end += 1
    lengths = (len(ref) - start - end, len(alt) - start - end)
    if lengths == (1, 1):
        return None
    if min(lengths) or not max(lengths):
        return "unsupported_edit_type"
    return "unsupported_edit_size" if max(lengths) > 50 else None


def reject(fasta, contig, raw_pos, ref, alt):
    if contig is None:
        return "unsupported_contig"
    if "," in alt:
        return "multiallelic"
    if not DNA.fullmatch(ref) or not DNA.fullmatch(alt):
        return "ambiguous_or_symbolic_allele"
    if (not raw_pos.isascii() or not raw_pos.isdigit() or len(raw_pos) > 10
            or (pos := int(raw_pos)) < 1 or pos - 1 + len(ref) > contig.length):
        return "bad_position"
    if fasta.fetch(contig.accession, pos - 1, pos - 1 + len(ref)).upper() != ref:
        return "ref_mismatch"
    return edit_reason(ref, alt)


def tool_versions():
    result = subprocess.run(["bcftools", "--version"], capture_output=True, text=True, check=True)
    lines = result.stdout.splitlines()
    if lines[0] != f"bcftools {BCFTOOLS_VERSION}":
        raise ValueError(f"expected bcftools {BCFTOOLS_VERSION}; found {lines[0]}")
    return {"bcftools": BCFTOOLS_VERSION, "bcftools_htslib": lines[1].split()[-1]}


def equivalent(fasta, accession, raw, normalized):
    raw_pos, raw_ref, raw_alt = raw
    pos, ref, alt = normalized
    start = min(raw_pos, pos) - 1
    segment = fasta.fetch(accession, start, max(raw_pos - 1 + len(raw_ref), pos - 1 + len(ref))).upper()

    def apply(p, r, a):
        offset = p - 1 - start
        return segment[:offset] + a + segment[offset + len(r):]

    return apply(raw_pos, raw_ref, raw_alt) == apply(pos, ref, alt)


def normalize_batch(batch, contigs, fasta, target, scratch, emit, timings, *, remaining=None):
    source = scratch / "batch.vcf"
    destination = scratch / "normalized.vcf"
    started = perf_counter()
    pending = {record.ordinal: (record, contig) for record, contig in batch}
    with source.open("w") as out:
        out.write("##fileformat=VCFv4.2\n")
        for c in contigs.values():
            out.write(f"##contig=<ID={c.accession},length={c.length}>\n")
        out.write(COLUMNS + "\n")
        for record, contig in batch:
            if remaining is not None:
                remaining()
            out.write(f"{contig.accession}\t{record.pos}\t{record.ordinal}\t"
                      f"{record.ref}\t{record.alt}\t.\t.\t.\n")
    subprocess.run([
        "bcftools", "norm", "--fasta-ref", str(target), "--check-ref", "e",
        "--no-version", "-Ov", "-o", str(destination), str(source),
    ], check=True, capture_output=True, text=True, timeout=remaining() if remaining is not None else None)
    timings["normalization"] += perf_counter() - started
    started = perf_counter()
    with destination.open() as result:
        for line in result:
            if remaining is not None:
                remaining()
            if line.startswith("#"):
                continue
            row = Record.read(0, line)
            pair = pending.pop(int(row.identifier), None)
            if pair is None:
                raise ValueError(f"extra or duplicate normalizer output: {row.identifier}")
            record, contig = pair
            original = (int(record.pos), record.ref, record.alt)
            if (row.chrom != contig.accession
                    or reject(fasta, contig, row.pos, row.ref, row.alt)):
                raise ValueError(f"invalid normalizer output at source ordinal {record.ordinal}")
            normalized = (int(row.pos), row.ref, row.alt)
            if not equivalent(fasta, row.chrom, original, normalized):
                raise ValueError(f"normalizer changed allele at source ordinal {record.ordinal}")
            emit(record, contig, normalized)
    if pending:
        raise ValueError(f"missing normalizer output at source ordinal {min(pending)}")
    timings["revalidation_and_copy"] += perf_counter() - started


def stream_rows(source, contigs, fasta, target, scope, emit, scratch_parent, batch_size=25_000):
    aliases = alias_table(contigs)
    per_chrom = {}
    timings = Counter()
    scanned = 0
    batch = []
    with TemporaryDirectory(dir=scratch_parent) as scratch_dir:
        scratch = Path(scratch_dir)
        started = perf_counter()
        for scanned, line in enumerate(source, 1):
            label = line.split("\t", 1)[0]
            contig = aliases.get(label)
            chrom = contig.chromosome if contig else label
            if scope and chrom not in scope:
                continue
            counters = per_chrom.setdefault(chrom, {"selected": 0, "accepted": 0, "rejected": Counter()})
            if scope and counters["selected"] >= scope[chrom]:
                continue
            counters["selected"] += 1
            record = Record.read(scanned, line)
            if reason := reject(fasta, contig, record.pos, record.ref, record.alt):
                counters["rejected"][reason] += 1
                continue
            counters["accepted"] += 1
            batch.append((record, contig))
            if len(batch) >= batch_size:
                timings["scan_and_prefilter"] += perf_counter() - started
                normalize_batch(batch, contigs, fasta, target, scratch, emit, timings)
                batch.clear()
                started = perf_counter()
        timings["scan_and_prefilter"] += perf_counter() - started
        if batch:
            normalize_batch(batch, contigs, fasta, target, scratch, emit, timings)
    if scope and any(per_chrom.get(chrom, {}).get("selected") != limit for chrom, limit in scope.items()):
        raise ValueError("source did not satisfy all deterministic selection quotas")
    return scanned, per_chrom, timings


def open_vcf(path):
    return gzip.open(path, "rt", encoding="utf-8", newline="")
