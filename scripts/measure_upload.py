"""Measure real loopback request time for derived public fixture inputs."""
import argparse
import hashlib
import json
import statistics
from collections import Counter
from pathlib import Path
from time import perf_counter

import httpx

from gvap.inputs import write_json


def measure(url, fixture):
    source = fixture.read_bytes()
    header = [line for line in source.splitlines() if line.startswith(b"#")]
    examples = [line for line in source.splitlines() if not line.startswith(b"#")]
    results = []
    with httpx.Client(base_url=url, timeout=30) as client:
        dataset = client.get("/v1/dataset").raise_for_status().json()
        assert dataset["scope"] == "full" and dataset["annotation_enabled"]
        for count in (len(examples), 10_000):
            payload = b"\n".join(header + [examples[i % len(examples)] for i in range(count)]) + b"\n"
            samples, baseline = [], None
            for trial in range(4):
                started = perf_counter()
                response = client.post("/v1/annotate", content=payload, headers={
                    "Origin": "http://127.0.0.1:3000", "Content-Type": "application/vcf",
                    "X-GVAP-Assembly": "GRCh38", "X-GVAP-Release": dataset["release_id"],
                }).raise_for_status()
                content = response.json()
                elapsed = perf_counter() - started
                outcomes = dict(Counter(row["status"] for row in content["results"]))
                assert content["release_id"] == dataset["release_id"] and sum(outcomes.values()) == count
                if trial:
                    assert outcomes == baseline
                    samples.append({"http_seconds": elapsed, "matcher_seconds": content["seconds"]["total"],
                                    "response_bytes": len(response.content)})
                else:
                    baseline = outcomes
            results.append({"rows": count, "bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest(),
                            "outcomes": baseline, "samples": samples,
                            "median_http_seconds": statistics.median(x["http_seconds"] for x in samples)})
    return {"scope": "full", "release_id": dataset["release_id"], "public_fixture": str(fixture),
            "fixture_sha256": hashlib.sha256(source).hexdigest(), "warmups": 1, "trials": 3,
            "protocol": "Loopback HTTP upload, parsing, matching, response download and JSON decode. "
                        "Larger fixture cycles the seven example rows in memory. Uvicorn startup verification, browser rendering "
                        "and CSV export are outside measured time.", "results": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--fixture", type=Path, default=Path("web/public/demo/example.vcf"))
    parser.add_argument("--out", type=Path, default=Path("reports/phase3/upload-timings.json"))
    args = parser.parse_args()
    result = measure(args.url, args.fixture)
    write_json(args.out, result)
    print(json.dumps(result, indent=2))
