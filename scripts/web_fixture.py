"""Create or serve a compact offline catalog in an explicitly disposable DB."""
import argparse
import hashlib
import io
import os
from pathlib import Path

import pysam
import uvicorn
from alembic import command
from alembic.config import Config

from gvap import catalog, database, matching
from gvap.api import create_app
from gvap.cli import db_cursor
from gvap.upload import UploadConfig
from gvap.variants import COLUMNS, Contig, read_header

ASSEMBLY = {"name": "GRCh38.p14", "accession": "GCF_000001405.40",
            "vcf_source": "ClinVar", "vcf_reference": "GRCh38"}
ACCESSION = "NC_000001.11"
REFERENCE = "CAAAAAGTACGT" + "ACGT" * 120
DATE = "2026-11-01"


def seed(db, path):
    path.mkdir(parents=True, exist_ok=True)
    fasta_path = path / "fixture.fa"
    fasta_path.write_text(f">{ACCESSION}\n{REFERENCE}\n")
    pysam.faidx(str(fasta_path))
    with db_cursor(db) as (cursor, _):
        migrated = cursor.execute("SELECT to_regclass('dataset_release') AS relation").fetchone()["relation"]
        if migrated:
            try:
                existing = catalog.resolve(cursor)
            except catalog.Missing:
                pass
            else:
                if existing["scope"] != "test":
                    raise RuntimeError("Fixture database contains a real snapshot.")
                return matching.Reference(fasta_path, path, {})
    config = Config("alembic.ini")
    command.upgrade(config, "0001_snapshot")
    contigs = {"1": Contig("1", ACCESSION, len(REFERENCE), ("1", "chr1", ACCESSION))}
    info_defs = ("GENEINFO", "ALLELEID", "RS", "CLNSIG", "CLNREVSTAT", "CLNSIGCONF", "CLNDN", "CLNSIGSCV")
    header = [
        "##fileformat=VCFv4.2", "##source=ClinVar", "##reference=GRCh38", f"##fileDate={DATE}",
        '##ID=<Description="ClinVar Variation ID">',
        *(f'##INFO=<ID={field},Number=.,Type=String,Description="Synthetic fixture">' for field in info_defs),
        COLUMNS,
    ]
    alleles = [(4, "A", "AA"), (5, "A", "AA")] + [
        (pos, REFERENCE[pos-1], "A" if REFERENCE[pos-1] != "A" else "T") for pos in range(13, 32)
    ]
    records = []
    for idx, (pos, ref, alt) in enumerate(alleles, 1):
        gene = "BRCA1:672" if idx <= 16 else "TP53:7157" if idx <= 19 else "CFTR:1080"
        sign = "Benign" if idx <= 9 else "Pathogenic"
        info = (f"GENEINFO={gene};ALLELEID={500+idx};RS={5000+idx};CLNSIG={sign};"
                f"CLNREVSTAT=criteria_provided,_single_submitter;CLNDN=not_provided;CLNSIGSCV=SCV000000{idx:03d}")
        line = f"1\t{pos}\t{100+idx}\t{ref}\t{alt}\t.\t.\t{info}"
        records.append(line)
    payload = "\n".join(header + records) + "\n"
    identity = {"scope": "test", "source_date": DATE, "source_sha256": hashlib.sha256(payload.encode()).hexdigest()}
    artifact = {"filename": "synthetic fixture", "sha256": identity["source_sha256"], "url": ""}
    provenance = {"assembly": ASSEMBLY, "source": artifact, "reference_files": {"fasta": artifact, "report": artifact}}
    with pysam.FastaFile(str(fasta_path)) as fasta, io.StringIO(payload) as source:
        _, defs = read_header(source, ASSEMBLY, DATE)
        database.load(db, identity=identity, provenance=provenance, assembly=ASSEMBLY, source=source,
                      definitions=defs, contigs=contigs, fasta=fasta, fasta_path=fasta_path,
                      selection=None, scratch=path, metrics={"stage_seconds": {}}, activate=True)
    command.upgrade(config, "head")
    return matching.Reference(fasta_path, path, {})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8001)
    args = parser.parse_args()
    if not os.environ.get("GVAP_BROWSER_DATABASE_URL"):
        parser.error("set GVAP_BROWSER_DATABASE_URL to the dedicated disposable browser database")
    os.environ["GVAP_DATABASE_URL"] = os.environ["GVAP_BROWSER_DATABASE_URL"]
    db = database.engine()
    reference = seed(db, Path(".cache/phase3-browser"))
    app = create_app(db, reference=reference, upload_config=UploadConfig(enabled=True))
    uvicorn.run(app, port=args.port, host="127.0.0.1", access_log=False, proxy_headers=False)
