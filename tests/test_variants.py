import gzip
import hashlib
import io
import subprocess
from pathlib import Path

import pytest

from conftest import ACCESSION, ASSEMBLY, DATE, row, vcf
from gvap import inputs, variants


def test_header_uses_source_definitions():
    text = vcf(row(2, 10, "A", "G", "CLNSIGCONF=Benign(2)|Likely_pathogenic(1);"
                   "CLNREVSTAT=criteria_provided,_conflicting_classifications;"
                   "CLNSIGINCL=30:Pathogenic;CLNDN=not_provided;CLNSIGSCV=SCV123.2|SCV456;ONC=."))
    with io.StringIO(text) as source:
        _, definitions = variants.read_header(source, ASSEMBLY, DATE)
        record = variants.Record.read(1, next(source))
    assert record.fields(definitions) == {
        "CLNSIGCONF": "Benign(2)|Likely_pathogenic(1)",
        "CLNREVSTAT": "criteria_provided,_conflicting_classifications",
        "CLNSIGINCL": "30:Pathogenic", "CLNDN": "not_provided",
        "CLNSIGSCV": "SCV123.2|SCV456", "ONC": ".",
    }
    assert "CLNSIG" in definitions and "CLNSIG" not in record.fields(definitions)


@pytest.mark.parametrize("old,new", [
    ("reference=GRCh38", "reference=GRCh37"),
    ("source=ClinVar", "source=another"),
    ("fileDate=2026-10-04", "fileDate=2026-10-05"),
    ('ID=<Description="ClinVar Variation ID">', 'ID=<Description="Other ID">'),
])
def test_wrong_header(old, new):
    with pytest.raises(ValueError, match="manifest"):
        variants.read_header(io.StringIO(vcf().replace(old, new)), ASSEMBLY, DATE)


def test_aliases_and_wrong_reference_metadata(reference, reference_files):
    _, contigs, fasta = reference
    aliases = variants.alias_table(contigs)
    assert set(aliases) == {"1", "chr1", ACCESSION, "CM000663.2"}
    assert {c.accession for c in aliases.values()} == {ACCESSION}
    _, report = reference_files
    with pytest.raises(ValueError, match="expected nuclear assembly"):
        variants.assembly_report(report, ASSEMBLY | {"accession": "wrong"}, fasta, ("1",))
    report.write_text(report.read_text().replace("\t12\t", "\t13\t"))
    with pytest.raises(ValueError, match="FASTA index"):
        variants.assembly_report(report, ASSEMBLY, fasta, ("1",))


@pytest.mark.parametrize("pos,ref,alt,chrom,expected", [
    ("1", "C", "A", "1", None), ("12", "T", "A", "1", None),
    ("12", "TA", "T", "1", "bad_position"), ("0", "C", "T", "1", "bad_position"),
    ("-1", "C", "T", "1", "bad_position"), ("13", "T", "A", "1", "bad_position"),
    ("5", "AT", "A", "1", "ref_mismatch"), ("5", "A", "G", "MT", "unsupported_contig"),
    ("5", "A", "G,C", "1", "multiallelic"), ("5", "A", "<DEL>", "1", "ambiguous_or_symbolic_allele"),
    ("5", "A", ".", "1", "ambiguous_or_symbolic_allele"), ("5", "A", "a", "1", "ambiguous_or_symbolic_allele"),
    ("5", "A", "N", "1", "ambiguous_or_symbolic_allele"), ("5", "A", "AT]2:2]", "1", "ambiguous_or_symbolic_allele"),
    ("5", "A", "A", "1", "unsupported_edit_type"), ("5", "AA", "TC", "1", "unsupported_edit_type"),
    ("5", "AA", "TCG", "1", "unsupported_edit_type"),
    ("5", "A", "A" + "T"*51, "1", "unsupported_edit_size"),
    ("5", "A", "A" + "T"*50, "1", None),
])
def test_rejection_codes(reference, pos, ref, alt, chrom, expected):
    _, contigs, fasta = reference
    assert variants.reject(fasta, contigs.get(chrom), pos, ref, alt) == expected


def test_normalization_and_selection(reference, tmp_path):
    path, contigs, fasta = reference
    variants.tool_versions()
    source = io.StringIO(vcf(
        row(1, 1, "T", "G"),                       # wrong REF counts toward selection
        row(4, 2, "A", "AA", chrom="chr1"),       # CAAAAA -> CAAAAAA
        row(5, 3, "A", "AA", chrom=ACCESSION),     # same canonical insertion, distinct ID
        row(4, 4, "AA", "A"),                      # CAAAAA -> CAAAA
        row(5, 5, "AAG", "AAT"),                   # padded G>T
        row(1, 6, "CA", "A"),                      # delete first base, right anchor
        row(1, 7, "C", "TC"),                      # insert before first base
        row(12, 8, "T", "TG"),                     # append at end
        row(7, 9, "G", "C"),                       # beyond the quota
    ))
    variants.read_header(source, ASSEMBLY, DATE)
    output = {}
    scanned, stats, _ = variants.stream_rows(
        source, contigs, fasta, path, {"1": 8},
        lambda record, c, allele: output.update({record.ordinal: allele}), tmp_path, batch_size=2,
    )
    assert (scanned, stats["1"]) == (9, {"selected": 8, "accepted": 7, "rejected": {"ref_mismatch": 1}})
    assert output == {2: (1, "C", "CA"), 3: (1, "C", "CA"), 4: (1, "CA", "C"),
                      5: (7, "G", "T"), 6: (1, "CA", "A"), 7: (1, "C", "TC"),
                      8: (12, "T", "TG")}


@pytest.mark.parametrize("mode", ["missing", "extra", "modified", "failure"])
def test_normalizer_anomalies_abort(reference, tmp_path, monkeypatch, mode):
    path, contigs, fasta = reference
    source = io.StringIO(vcf(row(5, 1, "A", "G")))
    variants.read_header(source, ASSEMBLY, DATE)

    def run(args, **kwargs):
        output = Path(args[args.index("-o") + 1])
        line = row(5, 1, "A", "G", chrom=ACCESSION) + "\n"
        if mode == "failure":
            raise subprocess.CalledProcessError(1, args)
        output.write_text({"missing": "", "extra": line * 2,
                           "modified": line.replace("\tG\t", "\tC\t")}[mode])

    monkeypatch.setattr(variants.subprocess, "run", run)
    with pytest.raises((ValueError, subprocess.CalledProcessError), match="normalizer|returned"):
        variants.stream_rows(source, contigs, fasta, path, None, lambda *_: None, tmp_path)


def test_cache_verifies_complete_file_and_tracks_derived_separately(tmp_path, monkeypatch):
    content = gzip.compress(b">NC_000001.11\nCAAAAAGTACGT\n")
    spec = {"filename": "test.fna.gz", "url": "https://example.invalid/test.fna.gz",
            "md5": hashlib.md5(content, usedforsecurity=False).hexdigest()}

    def fake_download(args, **kwargs):
        Path(args[args.index("--output") + 1]).write_bytes(content)

    monkeypatch.setattr(inputs.subprocess, "run", fake_download)
    with pytest.raises(ValueError, match="test.fna.gz"):
        inputs.fetch(tmp_path, spec | {"md5": "0"*32})
    assert not (tmp_path / spec["filename"]).exists()
    receipt = inputs.fetch(tmp_path, spec)
    path, verified = inputs.cached(tmp_path, spec)
    assert receipt == verified
    assert verified["sha256"] == hashlib.sha256(content).hexdigest()
    fasta, derived = inputs.prepare_fasta(tmp_path, path, verified["sha256"])
    assert derived["fasta"]["sha256"] != verified["sha256"]
    fasta.with_suffix(".fa.fai").write_text("changed")
    with pytest.raises(ValueError, match="derived FASTA or index digest mismatch"):
        inputs.prepare_fasta(tmp_path, path, verified["sha256"])
    path.write_bytes(content[:-1])
    with pytest.raises(ValueError, match="expected MD5"):
        inputs.cached(tmp_path, spec)
