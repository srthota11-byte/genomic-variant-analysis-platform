"""Verify complete upstream artifacts and build a separately hashed FASTA."""
import fcntl
import gzip
import hashlib
import json
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from urllib.parse import urlparse

import pysam


def now():
    return datetime.now(timezone.utc).isoformat()


def digests(path):
    md5 = hashlib.md5(usedforsecurity=False)
    sha256 = hashlib.sha256()
    size = 0
    with path.open("rb") as file:
        while chunk := file.read(1024 * 1024):
            size += len(chunk)
            md5.update(chunk)
            sha256.update(chunk)
    return {"bytes": size, "md5": md5.hexdigest(), "sha256": sha256.hexdigest()}


def verify(path, spec):
    observed = digests(path)
    if observed["md5"] != spec["md5"]:
        raise ValueError(f"{path.name}: expected MD5 {spec['md5']}, got {observed['md5']}")
    return observed


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as scratch:
        tmp = Path(scratch) / path.name
        tmp.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
        os.replace(tmp, path)


def fetch(cache, spec):
    name = spec["filename"]
    if Path(name).name != name or urlparse(spec["url"]).scheme != "https":
        raise ValueError(f"unsafe input specification: {spec}")
    path = cache / name
    receipt = cache / f"{name}.json"
    partial = cache / f".{name}.part"
    with (cache / f".{name}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists():
            return cached(cache, spec)[1]

        for attempt in range(3):
            try:
                subprocess.run([
                    "curl", "--fail", "--silent", "--show-error", "--location",
                    "--proto", "=https", "--proto-redir", "=https", "--connect-timeout", "15",
                    "--max-time", "1800", "--continue-at", "-", "--output", str(partial), spec["url"],
                ], check=True, timeout=1810)
                break
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
                if attempt == 2:
                    raise ValueError(f"{name}: download failed after 3 attempts: {error}") from error
                sleep(2**attempt)
        try:
            observed = verify(partial, spec)
        except ValueError:
            partial.unlink()
            raise
        metadata = spec | observed | {"downloaded_at": now()}
        write_json(receipt, metadata)
        os.replace(partial, path)
        return metadata


def fetch_all(cache, manifest):
    cache.mkdir(parents=True, exist_ok=True)
    artifacts = manifest["sources"] | manifest["reference"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {key: pool.submit(fetch, cache, spec) for key, spec in artifacts.items()}
        result = {key: job.result() for key, job in jobs.items()}
    return result


def cached(cache, spec):
    path = cache / spec["filename"]
    metadata = json.loads((cache / f"{path.name}.json").read_text())
    observed = verify(path, spec)
    if not metadata.get("downloaded_at") or any(
        metadata.get(k) != v for k, v in (spec | observed).items()
    ):
        raise ValueError(f"{path.name}: inconsistent verification receipt")
    return path, metadata


def prepare_fasta(cache, compressed, source_hash):
    folder = cache / f"derived-{source_hash}"
    target = folder / "reference.fa"
    index = folder / "reference.fa.fai"
    receipt = folder / "derived.json"
    if receipt.exists():
        recorded = json.loads(receipt.read_text())
        actual = {"fasta": digests(target), "fai": digests(index)}
        if recorded != actual:
            raise ValueError(f"{folder}: derived FASTA or index digest mismatch")
        return target, recorded
    # Publish the whole derived directory at once. A concurrent builder can
    # safely discard its private output if another builder already published.
    with TemporaryDirectory(dir=cache) as scratch:
        tmp = Path(scratch) / "derived"
        tmp.mkdir()
        fasta = tmp / target.name
        with gzip.open(compressed, "rb") as source, fasta.open("wb") as output:
            shutil.copyfileobj(source, output, length=1024 * 1024)
        pysam.faidx(str(fasta))
        observed = {"fasta": digests(fasta), "fai": digests(tmp / index.name)}
        write_json(tmp / receipt.name, observed)
        try:
            tmp.rename(folder)
        except OSError:
            if not receipt.exists():
                raise
            if json.loads(receipt.read_text()) != observed:
                raise ValueError(f"{folder}: concurrent derived FASTA digest mismatch")
    return target, observed
