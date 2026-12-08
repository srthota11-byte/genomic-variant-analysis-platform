from pathlib import Path

import pysam
import pytest

from gvap.variants import COLUMNS, assembly_report

ASSEMBLY = {"name": "GRCh38.p14", "accession": "GCF_000001405.40",
            "vcf_source": "ClinVar", "vcf_reference": "GRCh38"}
ACCESSION = "NC_000001.11"
DATE = "2026-10-04"
FIELDS = ("ALLELEID", "RS", "GENEINFO", "CLNSIG", "CLNREVSTAT", "CLNSIGCONF",
          "CLNDN", "CLNSIGSCV", "CLNSIGINCL", "ONC")


def vcf(*lines, date=DATE, build="GRCh38"):
    return "\n".join([
        "##fileformat=VCFv4.1", f"##fileDate={date}", "##source=ClinVar",
        f"##reference={build}", '##ID=<Description="ClinVar Variation ID">',
        *(f'##INFO=<ID={field},Number=.,Type=String,Description="fixture">' for field in FIELDS),
        COLUMNS, *lines, "",
    ])


def row(pos, identifier, ref, alt, info=".", chrom="1"):
    return f"{chrom}\t{pos}\t{identifier}\t{ref}\t{alt}\t.\t.\t{info}"


@pytest.fixture
def reference_files(tmp_path):
    fasta_path = tmp_path / "test.fa"
    fasta_path.write_text(f">{ACCESSION}\nCAAAAAGTACGT\n>NC_012920.1\nATGC\n")
    pysam.faidx(str(fasta_path))
    report = tmp_path / "assembly.txt"
    report.write_text(
        "# Assembly name: GRCh38.p14\n# RefSeq assembly accession: GCF_000001405.40\n"
        f"1\tassembled-molecule\t1\tChromosome\tCM000663.2\t=\t{ACCESSION}"
        "\tPrimary Assembly\t12\tchr1\n"
        "MT\tassembled-molecule\tMT\tMitochondrion\tJ01415.2\t=\tNC_012920.1"
        "\tnon-nuclear\t4\tchrM\n"
    )
    return fasta_path, report


@pytest.fixture
def reference(reference_files):
    fasta_path, report = reference_files
    with pysam.FastaFile(str(fasta_path)) as fasta:
        contigs, _ = assembly_report(report, ASSEMBLY, fasta, ("1",))
        yield fasta_path, contigs, fasta
