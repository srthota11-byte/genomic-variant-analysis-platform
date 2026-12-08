"""Bounded VCF parser and release-pinned annotation for local uploads."""
import asyncio
import io
import os
import re
import subprocess
from dataclasses import dataclass
from ipaddress import ip_address
from time import monotonic

from fastapi import HTTPException, Request
from psycopg.errors import QueryCanceled
from starlette.concurrency import run_in_threadpool

from gvap import catalog, matching, variants
from gvap.cli import db_cursor

MAX_BYTES = 5 * 1024 * 1024
BODY_TIMEOUT_SECONDS = 30
PROCESSING_TIMEOUT_SECONDS = 30
SUPPORTED_FORMAT = {"##fileformat=VCFv4.1", "##fileformat=VCFv4.2"}
DECLARATION = re.compile(
    r"(?<![A-Za-z0-9])(?:GRCh[0-9]+(?:\.p[0-9]+)?|hg[0-9]+|NCBI[0-9]+|hs37d5|b37|"
    r"(?:T2T-)?CHM13(?:v[0-9]+(?:\.[0-9]+)*)?|GC[FA]_[0-9]{9}\.[0-9]+)"
    r"(?![A-Za-z0-9]|\.[0-9])", re.IGNORECASE
)
CONTIG_PAIR = re.compile(r'([A-Za-z][A-Za-z0-9_]*)=("(?:[^"\\]|\\.)*"|[^,"<>\s]+)')


class VcfError(ValueError):
    """A safe, actionable message without user-supplied data."""


class ProcessingTimeout(TimeoutError):
    """Upload processing exhausted its shared deadline."""


@dataclass(frozen=True)
class ProcessingDeadline:
    expires_at: float

    def remaining(self):
        seconds = self.expires_at - monotonic()
        if seconds <= 0:
            raise ProcessingTimeout
        return seconds


class UploadCursor:
    """Apply the remaining upload budget before each catalog statement."""

    def __init__(self, cursor, remaining):
        self.cursor = cursor
        self.remaining = remaining

    def execute(self, statement, params=None, **kwargs):
        # PostgreSQL interprets zero as an unlimited statement timeout.
        budget_ms = max(1, int(self.remaining() * 1000))
        self.cursor.execute("SELECT set_config('statement_timeout', %s, true)", (f"{budget_ms}ms",))
        self.remaining()
        return self.cursor.execute(statement, params, **kwargs)


@dataclass(frozen=True)
class UploadConfig:
    origin: str = "http://127.0.0.1:3000"
    enabled: bool = False
    container_bridge: bool = False

    @classmethod
    def from_env(cls):
        origin = os.environ.get("GVAP_APP_ORIGIN", cls.origin)
        if not re.fullmatch(r"http://(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?", origin):
            raise ValueError("GVAP_APP_ORIGIN must be an exact HTTP loopback origin")
        return cls(origin, os.environ.get("GVAP_ENABLE_UPLOAD") == "1",
                   os.environ.get("GVAP_UPLOAD_CONTAINER_BRIDGE") == "1")


def check_build(value, release):
    assembly = release["provenance"].get("assembly", {})
    allowed = {v.lower() for v in ("GRCh38", "hg38", "GCA_000001405.29", release["assembly"],
                                    assembly.get("name", "GRCh38.p14"))}
    recognized = DECLARATION.findall(value)
    if any(build.lower() not in allowed for build in recognized):
        raise VcfError("A declared reference or contig assembly conflicts with the selected GRCh38.p14 release.")


def parse_contig(line, aliases, release):
    if not line.startswith("##contig=<") or not line.endswith(">"):
        raise VcfError("Use well-formed ##contig=<ID=...,length=...,assembly=...> declarations.")
    payload = line[len("##contig=<"):-1]
    fields = {}
    position = 0
    while position < len(payload):
        match = CONTIG_PAIR.match(payload, position)
        if not match or match[1].lower() in fields:
            raise VcfError("A contig header contains an invalid or repeated field.")
        fields[match[1].lower()] = match[2].strip('"')
        position = match.end()
        if position == len(payload):
            break
        if payload[position] != "," or position + 1 == len(payload):
            raise VcfError("Separate contig header fields with commas.")
        position += 1
    label = fields.get("id")
    if not label or re.search(r'\s|[,<>"\\]', label):
        raise VcfError("A contig header is missing a valid ID.")
    check_build(fields.get("assembly", ""), release)
    contig = aliases.get(label)
    if contig is None and re.fullmatch(r"NC_\d+\.\d+", label):
        stem = label.rsplit(".", 1)[0]
        if any(c.accession.rsplit(".", 1)[0] == stem for c in aliases.values()):
            raise VcfError("A nuclear RefSeq version conflicts with the pinned GRCh38.p14 contig.")
    if contig is not None and "length" in fields:
        expected = str(contig.length)
        if fields["length"] != expected:
            raise VcfError("A declared contig length differs from the pinned GRCh38.p14 reference.")
    return label


def parse(data, aliases, release, *, remaining=None):
    if data.startswith(b"\x1f\x8b"):
        raise VcfError("Decompress the file and select a plain-text .vcf file.")
    if data.startswith(b"BCF"):
        raise VcfError("Convert BCF into a plain-text, sites-only VCF 4.1 or 4.2 file.")
    try:
        source = io.StringIO(data.decode("utf-8"), newline=None)
    except UnicodeDecodeError:
        raise VcfError("Save the VCF as plain UTF-8 text.") from None
    if b"\0" in data:
        raise VcfError("Remove binary content and upload a plain UTF-8 VCF.")
    if source.readline().rstrip("\n") not in SUPPORTED_FORMAT:
        raise VcfError("Start the file with ##fileformat=VCFv4.1 or ##fileformat=VCFv4.2.")
    declared = set()
    data_start = 0
    for number, line in enumerate(source, 2):
        if remaining is not None:
            remaining()
        line = line.rstrip("\n")
        if line == variants.COLUMNS:
            data_start = number
            break
        if line.startswith("#CHROM\t"):
            raise VcfError("Use the eight standard sites-only columns. Remove FORMAT and sample columns.")
        if line.startswith("##fileformat=") or not re.fullmatch(r"##[A-Za-z0-9_.-]+=[^\t]*", line):
            raise VcfError("Use valid ##key=value metadata followed by the sites-only #CHROM header.")
        if line.startswith("##reference="):
            check_build(line.partition("=")[2], release)
        if line.startswith("##contig="):
            label = parse_contig(line, aliases, release)
            if label in declared:
                raise VcfError("Remove duplicate ##contig declarations for the same ID.")
            declared.add(label)
    if not data_start:
        raise VcfError("Add the tab-separated eight-column #CHROM header.")
    items, originals = [], []
    for source_line, line in enumerate(source, data_start + 1):
        if remaining is not None:
            remaining()
        line = line.rstrip("\n")
        if len(items) >= matching.MAX_BATCH:
            raise OverflowError("The VCF exceeds 10,000 data rows.")
        fields = line.split("\t", 8)
        padded = fields[:5] + [""] * max(0, 5 - len(fields))
        chrom, pos, identifier, ref, alt = padded
        originals.append({"source_line": source_line, "contig": chrom, "pos": pos,
                          "vcf_id": identifier, "ref": ref, "alt": alt})
        valid = (len(fields) == 8 and not line.startswith("#") and re.fullmatch(r"[0-9]{1,10}", pos)
                 and all(fields) and not any(char.isspace() for char in chrom + identifier + ref + alt))
        items.append({"assembly": release["assembly"], "contig": chrom, "pos": int(pos), "ref": ref, "alt": alt}
                     if valid else None)
    if not items:
        raise VcfError("Add at least one data row after the header.")
    return items, originals


def annotate(db, reference, data, release_id=None, *, deadline=None):
    remaining = deadline.remaining if deadline is not None else None
    try:
        if remaining is not None:
            remaining()
        with db_cursor(db) as (cursor, _):
            if remaining is not None:
                cursor = UploadCursor(cursor, remaining)
                cursor.execute("SET LOCAL log_parameter_max_length_on_error = 0")
            snapshot = catalog.resolve(cursor, release_id)
            if snapshot["provenance"].get("assembly", {}).get("vcf_reference", "GRCh38") != "GRCh38":
                raise VcfError("The selected catalog does not use GRCh38.")
            contigs = catalog.contigs_for(cursor, snapshot)
            items, originals = parse(data, variants.alias_table(contigs), snapshot, remaining=remaining)
            result = matching.match(cursor, reference, items, snapshot=snapshot, contigs=contigs, remaining=remaining)
            result["assembly_accession"] = snapshot["assembly"]
            result["source_date"] = snapshot["source_date"]
            for row, original in zip(result["results"], originals, strict=True):
                if remaining is not None:
                    remaining()
                row["original"] = original
                if row["status"] == "malformed":
                    row["reason"] = "malformed_vcf_row"
            if remaining is not None:
                remaining()
        if remaining is not None:
            remaining()
    except (QueryCanceled, subprocess.TimeoutExpired):
        if deadline is None:
            raise
        # The child has exited and db_cursor has unwound before this is returned.
        raise ProcessingTimeout from None
    except Exception:
        if remaining is not None:
            remaining()
        raise
    return result


def add_route(app, config):
    gate = asyncio.Lock()

    def release_after_worker(worker):
        if not worker.cancelled():
            worker.exception()  # A disconnected request no longer receives this exception.
        gate.release()

    @app.post("/v1/annotate", include_in_schema=config.enabled)
    async def upload(request: Request):
        if not config.enabled:
            raise HTTPException(404, "Local upload is disabled.")
        host = request.url.hostname
        peer = request.client.host if request.client else ""
        try:
            loopback = ip_address(peer).is_loopback
        except ValueError:
            loopback = False
        if (host not in {"127.0.0.1", "localhost", "::1"} or (not loopback and not config.container_bridge)
                or request.headers.get("origin") != config.origin):
            raise HTTPException(403, "Use the configured local app origin.")
        if request.headers.get("x-gvap-assembly") != "GRCh38":
            raise HTTPException(422, "Select GRCh38 before annotating.")
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/vcf":
            raise HTTPException(415, "Send the raw file with Content-Type application/vcf.")
        if request.headers.get("content-encoding", "identity").lower() != "identity":
            raise HTTPException(415, "Use an uncompressed request.")
        if gate.locked():
            raise HTTPException(429, "An annotation is already running. Try again when it finishes.")
        await gate.acquire()
        worker = None
        data = bytearray()
        try:
            try:
                async with asyncio.timeout(BODY_TIMEOUT_SECONDS):
                    async for chunk in request.stream():
                        if len(data) + len(chunk) > MAX_BYTES:
                            raise HTTPException(413, "The VCF exceeds 5 MiB.")
                        data.extend(chunk)
            except TimeoutError:
                raise HTTPException(408, "The VCF upload took too long.") from None
            deadline = ProcessingDeadline(monotonic() + PROCESSING_TIMEOUT_SECONDS)
            release_id = request.headers.get("x-gvap-release")
            worker = asyncio.create_task(run_in_threadpool(
                annotate, app.state.upload_db, app.state.reference, data, release_id, deadline=deadline,
            ))
            return await asyncio.shield(worker)
        except HTTPException:
            raise
        except ProcessingTimeout:
            raise HTTPException(504, "VCF annotation exceeded the processing deadline.") from None
        except OverflowError as error:
            raise HTTPException(413, str(error)) from None
        except catalog.Missing:
            raise HTTPException(404, "The selected release is unavailable.") from None
        except VcfError as error:
            raise HTTPException(422, str(error)) from None
        except ValueError:
            raise HTTPException(422, "Catalog release or reference verification failed.") from None
        except Exception:
            # An exception can contain a scratch path or input from native tooling.
            raise HTTPException(500, "Local annotation failed while processing the VCF.") from None
        finally:
            if worker is not None and not worker.done():
                worker.add_done_callback(release_after_worker)
            else:
                gate.release()
