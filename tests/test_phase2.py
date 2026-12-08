import json
from pathlib import Path

from fastapi.testclient import TestClient

from conftest import ACCESSION, ASSEMBLY, DATE, row, vcf
from gvap import catalog, database, matching
from gvap.api import create_app
from gvap.cli import db_cursor
from test_database import db, load_text

FIRST = vcf(
    row(4, 41, "A", "AA", "ALLELEID=55;RS=56;GENEINFO=SAME:9|.|SAME:12;"
        "CLNSIG=Benign|Likely_benign;CLNREVSTAT=criteria_provided,_single_submitter;CLNDN=not_provided;"
        "CLNSIGCONF=Benign(1)|Uncertain_significance(1);CLNSIGSCV=SCV123|SCV345.2"),
    row(5, 42, "A", "AA", "ALLELEID=41;RS=55;GENEINFO=Same:9;CLNSIGINCL=999:Pathogenic;"
        "CLNREVSTAT=no_assertion_criteria_provided"),
    row(7, 43, "G", "C", "GENEINFO=SAME:9;CLNSIG=Pathogenic"),
    row(12, 44, "T", "G", "CLNSIG=Benign;GENEINFO=OTHER:8"),
)
SECOND_DATE = "2026-11-01"
SECOND = vcf(row(7, 99, "G", "T", "GENEINFO=SAME:9"), date=SECOND_DATE)


def test_search_detail_and_pagination(db, reference_files, tmp_path):
    old = load_text(db, tmp_path, reference_files, FIRST, DATE, activate=True)["release_id"]
    new = load_text(db, tmp_path, reference_files, SECOND, SECOND_DATE)["release_id"]

    with TestClient(create_app(db)) as client:
        def find(kind, value, **extra):
            response = client.get("/v1/search", params={"kind": kind, "value": value, **extra})
            assert response.status_code == 200, response.text
            return response.json()

        def ids(payload):
            return [r["vcf_id"] for r in payload["hits"]]

        metadata = client.get("/v1/dataset").json()
        assert metadata["release_id"] == old
        assert metadata["counts"]["distinct_alleles"] == 3
        assert ids(find("variation_id", "41")) == ["41"]
        assert ids(find("allele_id", "41")) == ["42"]
        assert ids(find("rs", "RS55")) == ["42"]
        assert ids(find("rs", "999")) == []
        assert ids(find("gene", "sAmE")) == ["41", "42", "43"]
        assert ids(find("gene", "same", classification="Likely_benign")) == ["41"]
        assert ids(find("gene", "same", classification="Pathogenic")) == ["43"]
        assert ids(find("gene", "same", classification="Benign",
                        review_status="no_assertion_criteria_provided")) == []
        assert ids(find("coordinate", "chr1", start=1, end=7)) == ["41", "42", "43"]
        assert ids(find("coordinate", ACCESSION, start=2, end=6)) == []
        assert ids(find("coordinate", "CM000663.2", start=7)) == ["43"]
        assert ids(find("coordinate", "1", start=12)) == ["44"]
        for params in (
            {"kind": "coordinate", "value": "1", "start": 12, "end": 13},
            {"kind": "coordinate", "value": "MT", "start": 1},
            {"kind": "rs", "value": "x"},
            {"kind": "gene", "value": "same", "cursor": "bad"},
            {"kind": "gene", "value": "same", "limit": 101},
        ):
            assert client.get("/v1/search", params=params).status_code == 422
        first = find("gene", "same", limit=1)
        assert ids(first) == ["41"]
        with db_cursor(db) as (cursor, _):
            database.pointer(cursor, new)
        assert client.get("/v1/dataset").json()["release_id"] == new
        assert ids(find("gene", "same")) == ["99"]
        second = find("gene", "same", limit=1, cursor=first["next_cursor"])
        third = find("gene", "same", limit=1, cursor=second["next_cursor"])
        assert ids(second) == ["42"] and second["release_id"] == old
        assert ids(third) == ["43"] and third["next_cursor"] is None
        bad_cursor = client.get("/v1/search", params={"kind": "gene", "value": "other", "limit": 1,
                                                      "cursor": first["next_cursor"]})
        assert bad_cursor.status_code == 422
        identifier = first["hits"][0]["record_id"]
        detail = client.get(f"/v1/records/{identifier}").json()
        assert detail["normalized"] == {"contig": ACCESSION, "pos": 1, "ref": "C", "alt": "CA"}
        assert detail["original"] == {"contig": "1", "pos": 4, "ref": "A", "alt": "AA", "vcf_id": "41"}
        assert detail["conditions"]["CLNDN"] == "not_provided" and detail["conditions"]["CLNDISDB"] is None
        assert detail["source_info"]["GENEINFO"] == "SAME:9|.|SAME:12"
        assert detail["genes"] == [{"gene_id": "12", "source_symbol": "SAME"}, {"gene_id": "9", "source_symbol": "SAME"}]
        assert detail["germline"]["CLNSIGCONF"] == "Benign(1)|Uncertain_significance(1)"
        assert [r["accession"] for r in detail["contributing_submission_accessions"]] == ["SCV123", "SCV345.2"]
        included = client.get(f"/v1/records/{second['hits'][0]['record_id']}").json()
        assert included["included_germline"]["CLNSIGINCL"] == "999:Pathogenic"
        assert included["germline"]["CLNSIG"] is None
        assert client.get(f"/v1/records/{old}:995").status_code == 404
        assert client.get("/v1/records/invalid").status_code == 422


def test_local_matching_status_and_multiple_source_records(db, reference_files, tmp_path):
    release = load_text(db, tmp_path, reference_files, FIRST, DATE, activate=True)["release_id"]
    ref = matching.Reference(reference_files[0], tmp_path, {})
    good = {"assembly": ASSEMBLY["accession"], "contig": "CM000663.2", "pos": 4, "ref": "A", "alt": "AA"}
    items = [
        good, good | {"pos": 3}, good | {"pos": 8, "ref": "T", "alt": "C"},
        good | {"assembly": "GRCh37"}, good | {"ref": "C"},
        good | {"alt": "T,G"}, good | {"pos": 0}, good | {"pos": "4"}, {},
        good | {"pos": 12, "ref": "TA", "alt": "T"},
    ]
    with db_cursor(db) as (cursor, _):
        exact = matching.match(cursor, ref, items, "exact")
        normalized = matching.match(cursor, ref, items, release_id=release)
    assert [r["item"] for r in normalized["results"]] == list(range(1, len(items) + 1))
    assert [r["status"] for r in normalized["results"]] == [
        "matched", "matched", "valid_miss", "assembly_mismatch", "ref_mismatch",
        "unsupported", "unsupported", "malformed", "malformed", "unsupported",
    ]
    assert exact["results"][0]["matches"][0]["variation_ids"] == ["41"]
    assert exact["results"][1]["status"] == "valid_miss"
    assert [r["variation_ids"] for r in normalized["results"][1]["matches"]] == [["41"], ["42"]]
    assert all(not r["matches"] for r in normalized["results"][2:])


def test_frozen_panel_contains_provenance_and_independent_public_shifts():
    panel = json.loads(Path("benchmarks/matching-panel-v1.1.json").read_text())
    cases = panel["public"]["cases"]
    assert panel["public"]["scope"] == "full"
    assert len(cases) + len(panel["synthetic"]["cases"]) >= 40
    assert sum(c["expected_status"] == "matched" for c in cases) >= 12
    for kind in ("shifted_insertion", "shifted_deletion"):
        shifted = [c for c in cases if c["category"] == kind]
        assert shifted and all(c["window"]["equivalent_source_rows"] for c in shifted)
