from fastapi.testclient import TestClient
import pytest

from conftest import DATE, row
from gvap import matching
from gvap.api import create_app
from gvap.upload import MAX_BYTES, UploadConfig
from gvap.variants import COLUMNS
from test_database import db, load_text
from test_phase2 import FIRST

ORIGIN = "http://127.0.0.1:3000"
HEADERS = {"Origin": ORIGIN, "Content-Type": "application/vcf", "X-GVAP-Assembly": "GRCh38"}


def vcf(*lines, meta="", columns=COLUMNS):
    return f"##fileformat=VCFv4.2\n{meta}{columns}\n" + "\n".join(lines) + "\n"


@pytest.fixture
def client(db, tmp_path, reference_files):
    release = load_text(db, tmp_path, reference_files, FIRST, DATE, activate=True)["release_id"]
    reference = matching.Reference(reference_files[0], tmp_path, {})
    app = create_app(db, reference=reference, upload_config=UploadConfig(enabled=True))
    with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000)) as client:
        yield client, release


def test_disabled_upload_and_private_openapi(db):
    app = create_app(db, upload_config=UploadConfig())
    with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000)) as client:
        assert client.post("/v1/annotate", headers=HEADERS, content=b"secret").status_code == 404
        assert "/v1/annotate" not in client.get("/openapi.json").json()["paths"]


def test_rejects_untrusted_or_incomplete_request(client):
    web, _ = client
    for overrides, status in (
        ({"Origin": "https://untrusted.invalid"}, 403),
        ({"X-GVAP-Assembly": "GRCh37"}, 422),
        ({"Content-Type": "text/plain"}, 415),
        ({"Content-Encoding": "gzip"}, 415),
    ):
        assert web.post("/v1/annotate", headers=HEADERS | overrides, content=b"ignored").status_code == status
    assert web.post("/v1/annotate", headers={k:v for k,v in HEADERS.items() if k != "Origin"},
                    content=b"ignored").status_code == 403
    preflight = web.options("/v1/annotate", headers={
        "Origin": ORIGIN, "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type,x-gvap-assembly,x-gvap-release",
    })
    assert preflight.status_code == 200 and preflight.headers["Access-Control-Allow-Origin"] == ORIGIN


@pytest.mark.parametrize("payload,phrase", [
    (b"\x1f\x8b pretend", "Decompress"),
    (b"BCF\x02\x02", "Convert BCF"),
    (b"\xff", "UTF-8"),
    (b"##fileformat=VCFv4.3\n", "VCFv4.1"),
    (b"##fileformat=VCFv4.2\n##bad metadata\n", "valid ##key=value"),
    (vcf(row(3, ".", "A", "AA"), columns=COLUMNS + "\tFORMAT\tSECRET_PERSON"), "sample columns"),
    (vcf(row(3, ".", "A", "AA"), meta="##reference=file:///vcf/hg19.fa\n"), "conflicts"),
    (vcf(row(3, ".", "A", "AA"), meta="##reference=T2T-CHM13v2.0\n"), "conflicts"),
    (vcf(row(3, ".", "A", "AA"), meta="##contig=<ID=1,length=12,assembly=GRCh37>\n"), "conflicts"),
    (vcf(row(3, ".", "A", "AA"), meta="##contig=<ID=chr1,length=11>\n"), "length"),
    (vcf(row(3, ".", "A", "AA"), meta="##contig=<ID=NC_000001.10>\n"), "version"),
    (vcf(row(3, ".", "A", "AA"), meta="##contig=<ID=1,length=12,length=13>\n"), "repeated"),
])
def test_rejects_invalid_or_contradictory_vcf(client, payload, phrase):
    web, _ = client
    response = web.post("/v1/annotate", headers=HEADERS, content=payload)
    assert response.status_code == 422
    assert phrase in response.json()["detail"]
    assert "SECRET_PERSON" not in response.text


def test_bytes_and_row_limits_at_receiver(client):
    web, _ = client
    # An iterable request body exercises streamed upload without relying on Content-Length.
    for headers in (HEADERS, HEADERS | {"Content-Length": "3"}):
        result = web.post("/v1/annotate", headers=headers, content=(b"x" * (1024 * 1024) for _ in range(6)))
        assert result.status_code == 413 and "5 MiB" in result.text
    body = vcf(*[row(3, ".", "A", "AA")] * 10_001)
    result = web.post("/v1/annotate", headers=HEADERS, content=body)
    assert result.status_code == 413 and "10,000 data rows" in result.text
    assert web.post("/v1/annotate", headers=HEADERS, content=b"x" * MAX_BYTES).status_code == 422
    result = web.post("/v1/annotate", headers=HEADERS, content=vcf(*["invalid"] * 10_000))
    assert result.status_code == 200 and len(result.json()["results"]) == 10_000


def test_annotation_release_normalization_and_all_hits(client, tmp_path):
    web, release = client
    response = web.post("/v1/annotate", headers=HEADERS | {"X-GVAP-Release": release}, content=vcf(
        row(3, "=example", "A", "AA"), row(8, ".", "T", "C"), row(5, ".", "C", "A"),
        row(5, ".", "A", "<DEL>"), "one column",
        meta="##reference=https://example.invalid/unrecognized.fa\n##contig=<ID=chr1,length=12,assembly=hg38>\n",
    ))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["release_id"] == release
    assert [r["status"] for r in data["results"]] == ["matched", "valid_miss", "ref_mismatch", "unsupported", "malformed"]
    hit, miss, bad, *_ = data["results"]
    assert hit["original"]["source_line"] == 5 and hit["original"]["vcf_id"] == "=example"
    assert hit["normalized"]["pos"] == 1 and miss["normalized"]["pos"] == 8
    assert [r["variation_ids"] for r in hit["matches"]] == [["41"], ["42"]]
    assert "normalized" not in bad and not bad["matches"]
    assert hit["matches"][1]["record_id"].endswith(":2")
    assert not list(tmp_path.glob("tmp*"))


def test_cleanup_after_normalizer_failure(client, tmp_path, monkeypatch):
    web, _ = client

    def fail(*args, **kwargs):
        (args[4] / "private.vcf").write_text("DO NOT ECHO")
        raise RuntimeError("DO NOT ECHO")

    monkeypatch.setattr("gvap.variants.normalize_batch", fail)
    response = web.post("/v1/annotate", headers=HEADERS, content=vcf(row(3, ".", "A", "AA")))
    assert response.status_code == 500
    assert "DO NOT ECHO" not in response.text
    assert not list(tmp_path.glob("tmp*"))


PRIVATE_MARKER = "PRIVATE_VCF_TIMEOUT_SENTINEL"


def assert_private_timeout(response, capfd, caplog):
    assert response.status_code == 504
    assert response.json() == {"detail": "VCF annotation exceeded the processing deadline."}
    captured = capfd.readouterr()
    assert PRIVATE_MARKER not in response.text + captured.out + captured.err + caplog.text


def test_stalled_normalizer_is_killed_before_next_upload(client, tmp_path, monkeypatch, capfd, caplog):
    import os

    web, _ = client
    pid_file = tmp_path / "normalizer.pid"
    shim = tmp_path / "bcftools"
    shim.write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "Path(os.environ['GVAP_TEST_NORMALIZER_PID']).write_text(str(os.getpid()))\n"
        f"print({PRIVATE_MARKER!r}, file=sys.stderr, flush=True)\n"
        "time.sleep(60)\n"
    )
    shim.chmod(0o755)
    with monkeypatch.context() as stalled:
        stalled.setattr("gvap.upload.PROCESSING_TIMEOUT_SECONDS", 1)
        stalled.setenv("GVAP_TEST_NORMALIZER_PID", str(pid_file))
        stalled.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
        response = web.post("/v1/annotate", headers=HEADERS, content=vcf(row(3, PRIVATE_MARKER, "A", "AA")))
    assert_private_timeout(response, capfd, caplog)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)
    assert not list(tmp_path.glob("tmp*"))
    follow_up = web.post("/v1/annotate", headers=HEADERS, content=vcf(row(3, ".", "A", "AA")))
    assert follow_up.status_code == 200 and follow_up.json()["results"][0]["status"] == "matched"


def test_database_timeout_rolls_back_before_upload_slot_is_released(client, db, tmp_path, monkeypatch, capfd, caplog):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from psycopg.errors import QueryCanceled

    from gvap.cli import db_cursor

    web, _ = client
    cancelled, finish_cleanup = Event(), Event()

    def stalled_lookup(cursor, *_):
        setting = cursor.execute("SHOW log_parameter_max_length_on_error").fetchone()
        assert setting["log_parameter_max_length_on_error"] == "0"
        cursor.execute("CREATE TEMP TABLE annotation_timeout_probe (n int)")
        try:
            cursor.execute("SELECT pg_sleep(60), %s::text", (PRIVATE_MARKER,))
        except QueryCanceled as exc:
            assert "statement timeout" in exc.diag.message_primary
            cancelled.set()
            assert finish_cleanup.wait(timeout=10)
            raise

    with monkeypatch.context() as stalled:
        stalled.setattr("gvap.upload.PROCESSING_TIMEOUT_SECONDS", 1)
        stalled.setattr(matching, "lookup", stalled_lookup)
        with ThreadPoolExecutor(max_workers=1) as pool:
            request = pool.submit(web.post, "/v1/annotate", headers=HEADERS,
                                  content=vcf(row(3, PRIVATE_MARKER, "A", "AA")))
            try:
                assert cancelled.wait(timeout=10), "PostgreSQL never cancelled its active statement"
                assert web.post("/v1/annotate", headers=HEADERS, content=vcf(row(3, ".", "A", "AA"))).status_code == 429
            finally:
                finish_cleanup.set()
            response = request.result(timeout=10)
    assert_private_timeout(response, capfd, caplog)
    assert not list(tmp_path.glob("tmp*"))
    with db_cursor(db) as (cursor, _):
        assert cursor.execute("SELECT to_regclass('annotation_timeout_probe') AS name").fetchone()["name"] is None
    follow_up = web.post("/v1/annotate", headers=HEADERS, content=vcf(row(3, ".", "A", "AA")))
    assert follow_up.status_code == 200 and follow_up.json()["results"][0]["status"] == "matched"
