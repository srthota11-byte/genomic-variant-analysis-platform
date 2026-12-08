"""Seeded, paired PostgreSQL and real loopback HTTP search measurement."""
import argparse
import hashlib
import json
import math
import platform
import random
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path
from statistics import median
from time import perf_counter

import httpx

from gvap import catalog, database, matching
from gvap.cli import db_cursor, manifest_from
from gvap.inputs import now, write_json
from verify_full import storage

SEED = 20261101
TIMEOUT = 60


def generate(db, count):
    rng = random.Random(SEED)
    with db_cursor(db) as (cursor, _):
        release = catalog.resolve(cursor)
        if release["scope"] != "full":
            raise ValueError("benchmark requires an active full snapshot")
    # Set visibility and statistics with all integrity indexes intact before
    # generating the workload. The indexed run uses the same untouched rows.
    with db.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.exec_driver_sql(
            "VACUUM (ANALYZE) normalized_variant, source_record, source_identifier, record_gene, annotation"
        )
    with db_cursor(db) as (cursor, _):
        ident = release["id"]
        aliases = {r.accession: r.chromosome for r in catalog.contigs_for(cursor, release).values()}
        genes = cursor.execute("""
            SELECT lower(source_symbol) AS gene, count(*) AS n FROM record_gene WHERE release_id = %s
            GROUP BY 1 ORDER BY n DESC, gene LIMIT 50
        """, (ident,)).fetchall()
        rare = cursor.execute("""
            SELECT lower(source_symbol) AS gene FROM record_gene WHERE release_id = %s
            GROUP BY 1 HAVING count(*) <= 3 ORDER BY 1 LIMIT 50
        """, (ident,)).fetchall()
        samples = cursor.execute("""
            SELECT ordinal, contig, pos FROM source_record WHERE release_id = %s
                AND ordinal = ANY(%s::bigint[]) ORDER BY ordinal
        """, (ident, rng.sample(range(1, release["metrics"]["scanned"] + 1), count * 30))).fetchall()
        ids = cursor.execute("""
            SELECT kind, value, ordinal FROM source_identifier WHERE release_id = %s
              AND ordinal = ANY(%s::bigint[]) ORDER BY ordinal, kind, value
        """, (ident, [r["ordinal"] for r in samples])).fetchall()
        # Derive positive filters from the same source record as a common gene.
        filters = cursor.execute("""
            SELECT c.value AS classification, rv.value AS review
            FROM record_gene g JOIN annotation c USING (release_id, ordinal)
            JOIN annotation rv USING (release_id, ordinal)
            WHERE g.release_id = %s AND lower(g.source_symbol) = %s AND c.field = 'CLNSIG'
              AND rv.field = 'CLNREVSTAT' ORDER BY g.ordinal LIMIT %s
        """, (ident, genes[0]["gene"], count * 20)).fetchall()
        filters = sorted({(r["classification"], r["review"]) for r in filters})
        requests = []

        def add(category, query, token=None):
            if token:
                expected_args = {"page": token}
            else:
                expected_args = {"release_id": ident}
            requests.append({"class": category, "query": {k: v for k, v in asdict(query).items() if v is not None},
                             **expected_args})

        for r in rng.sample(genes[:20], count):
            add("gene_common", catalog.Search("gene", r["gene"].upper()))
        for r in rng.sample(rare, count):
            add("gene_rare", catalog.Search("gene", r["gene"].upper()))
        for kind in ("variation_id", "allele_id", "rs"):
            for value in rng.sample(sorted({r["value"] for r in ids if r["kind"] == kind}), count):
                add(f"{kind}_hit", catalog.Search(kind, ("rs" if kind == "rs" else "") + value))
        for kind in ("variation_id", "allele_id", "rs"):
            for _ in range(count):
                add("identifier_miss", catalog.Search(kind, str(rng.randrange(10**30, 10**31))))
        for r in rng.sample(samples, count):
            pos = r["pos"]
            add("coordinate_narrow", catalog.Search("coordinate", aliases[r["contig"]], pos, pos + 4))
        for r in rng.sample(samples, count):
            pos = r["pos"]
            add("coordinate_wide", catalog.Search("coordinate", aliases[r["contig"]], max(1, pos - 500_000), pos))
        for classification, review in (filters * count)[:count]:
            add("filtered", catalog.Search("gene", genes[0]["gene"], classification=classification, review_status=review))
        for r in rng.sample(genes[:20], count):
            q = catalog.Search("gene", r["gene"], limit=10)
            first = catalog.search(cursor, q, ident)
            assert first["next_cursor"]
            add("page_two", q, first["next_cursor"])
    return {"seed": SEED, "scope": "full", "release_id": ident, "cases_per_class": count, "requests": requests}


def call_http(client, req):
    params = dict(req["query"])
    if "page" in req:
        params["cursor"] = req["page"]
    else:
        params["release_id"] = req["release_id"]
    response = client.get("/v1/search", params=params)
    response.raise_for_status()
    return response.json()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def row_digest(rows):
    return digest([(r["ordinal"], r["vcf_id"], r["contig"], r["pos"], r["ref"], r["alt"]) for r in rows])


def environment(cursor):
    settings = cursor.execute("""
        SELECT name, setting, unit FROM pg_settings WHERE name = ANY(%s)
        ORDER BY name
    """, (["server_version", "shared_buffers", "work_mem", "maintenance_work_mem", "temp_buffers",
           "max_parallel_workers_per_gather", "effective_cache_size", "random_page_cost", "jit", "max_wal_size",
           "synchronous_commit", "plan_cache_mode", "statement_timeout"],)).fetchall()
    sizes = cursor.execute("""
        SELECT tablename, indexname, pg_relation_size(to_regclass(indexname)) AS bytes FROM pg_indexes
        WHERE schemaname='public' ORDER BY tablename, indexname
    """).fetchall()
    hardware = subprocess.run(
        ["sysctl", "-n", "hw.model", "hw.logicalcpu", "hw.memsize"], capture_output=True, text=True
    ).stdout.splitlines() if platform.system() == "Darwin" else []
    return {
        "platform": platform.platform(), "hardware_model_cpu_ram": hardware,
        "versions": {name: version(name) for name in ("fastapi", "uvicorn", "httpx", "psycopg", "SQLAlchemy")},
        "pg_settings": settings, "tables": storage(cursor), "indexes": sizes,
        "database_temp_stats": cursor.execute("""
            SELECT temp_files, temp_bytes, stats_reset::text AS stats_reset
            FROM pg_stat_database WHERE datname = current_database()
        """).fetchone(),
        "database_bytes": cursor.execute("SELECT pg_database_size(current_database()) AS bytes").fetchone()["bytes"],
    }


def capture(db, url, workload, count, prior, plan_path):
    if count != 3:
        raise ValueError("benchmark protocol uses three repeated one-client runs")
    requests = workload["requests"]
    n = len(requests)
    first_of_class = {}
    for index, request in enumerate(requests):
        first_of_class.setdefault(request["class"], index)
    ident = workload["release_id"]
    prepared = []
    expected_db, expected_http = [], []
    plans = {}
    with db_cursor(db) as (cursor, _), httpx.Client(base_url=url, timeout=TIMEOUT) as client:
        release = catalog.resolve(cursor)
        assert release["id"] == ident and release["scope"] == workload["scope"] == "full"
        cursor.execute(f"SET LOCAL statement_timeout = '{TIMEOUT}s'")
        for req in requests:
            query = catalog.Search(**req["query"])
            resolved, statement, params = catalog.build_search(cursor, query, req.get("release_id"), req.get("page"))
            assert resolved == ident
            prepared.append((statement, params))
            raw = cursor.execute(statement, params, prepare=False).fetchall()[:query.limit]
            expected_db.append(row_digest(raw))
            response = call_http(client, req)
            assert response["release_id"] == ident and row_digest(response["hits"]) == expected_db[-1]
            expected_http.append(digest(response))
            if req["class"] not in plans:
                plans[req["class"]] = cursor.execute(
                    "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + statement, params, prepare=False
                ).fetchone()["QUERY PLAN"]
        env = environment(cursor)
    expected = {"postgresql": expected_db, "http": expected_http}
    if prior is not None and (prior["ordered_result_digests"] != expected or prior["release_id"] != ident):
        raise ValueError("benchmark configurations produced different ordered results or snapshot IDs")

    write_json(plan_path, {"scope": "full", "release_id": ident, "plans": plans})
    print(f"checked ordered results and wrote {plan_path}", flush=True)

    def samples(surface, clients, indices):
        def run(indices_slice):
            records = []
            with db_cursor(db) as (cursor, _), httpx.Client(base_url=url, timeout=TIMEOUT) as client:
                cursor.execute(f"SET LOCAL statement_timeout = '{TIMEOUT}s'")
                for i in indices_slice:
                    req = requests[i]
                    start = perf_counter()
                    try:
                        if surface == "http":
                            payload = call_http(client, req)
                        else:
                            statement, params = prepared[i]
                            payload = cursor.execute(statement, params, prepare=False).fetchall()
                        ms = (perf_counter() - start) * 1000
                        hashed = digest(payload) if surface == "http" else row_digest(payload[:req["query"]["limit"]])
                        error = None if hashed == expected[surface][i] else "ordered result mismatch"
                    except Exception as err:
                        ms = (perf_counter() - start) * 1000
                        error = f"{type(err).__name__}: {err}"
                        if surface == "postgresql":
                            cursor.connection.rollback()
                            cursor.execute(f"SET LOCAL statement_timeout = '{TIMEOUT}s'")
                    records.append({"request": i, "class": req["class"], "ms": round(ms, 4), "error": error})
            return records
        if clients == 1:
            return run(indices)
        with ThreadPoolExecutor(max_workers=clients) as pool:
            return [record for group in pool.map(run, [indices[i::clients] for i in range(clients)]) for record in group]

    def summary(records):
        classes = sorted({req["class"] for req in requests})
        result = {}
        for c in classes:
            group = [r for r in records if r["class"] == c]
            t = sorted(r["ms"] for r in group if r["error"] is None)
            result[c] = {"attempts": len(group), "errors": len(group) - len(t),
                         "p50_ms": median(t) if t else None,
                         "p95_ms": t[math.ceil(.95 * len(t)) - 1] if t else None}
        return result

    measured = {}
    for surface in ("postgresql", "http"):
        measured[surface] = {}
        for clients in (1, 4):
            repeats = count if clients == 1 else 1
            warmup = samples(surface, clients, list(first_of_class.values()))
            raw = []
            for iteration in range(repeats):
                indices = list(range(n))
                random.Random(SEED + iteration).shuffle(indices)
                raw.append(samples(surface, clients, indices))
            measured[surface][str(clients)] = {
                "warmup_errors": [r for r in warmup if r["error"]],
                "warmup_requests": len(warmup), "runs": raw,
                "per_class": summary([r for run in raw for r in run]),
            }
            print(f"measured {surface} with {clients} client(s), {repeats * n} timed requests", flush=True)
    return {"scope": "full", "release_id": ident, "completed_at": now(),
            "timeout_seconds": TIMEOUT, "cache": "warm, no cache flushing; workload prechecked, then one representative warmup query per class for every surface/client configuration",
            "requests_per_run": n, "ordered_result_digests": expected, "environment": env,
            "latency": measured}, plans


def batch(db, cache):
    reference = matching.verified(cache, manifest_from(Path("inputs.json")))
    with db_cursor(db) as (cursor, _):
        release = catalog.resolve(cursor)
        assert release["scope"] == "full"
        ident = release["id"]
        rng = random.Random(SEED)
        positions = rng.sample(range(1, release["metrics"]["scanned"] + 1), 11_000)
        rows = cursor.execute("""
            SELECT original_chrom, original_pos, original_ref, original_alt FROM source_record
            WHERE release_id = %s AND ordinal = ANY(%s::bigint[]) ORDER BY ordinal LIMIT 10000
        """, (ident, positions)).fetchall()
        assert len(rows) == 10000
    items = [{"assembly": release["assembly"], "contig": r["original_chrom"], "pos": r["original_pos"],
              "ref": r["original_ref"], "alt": r["original_alt"]} for r in rows]
    timings = {}
    for size in (100, 1000, 10000):
        timings[str(size)] = []
        for iteration in range(4):
            with db_cursor(db) as (cursor, _):
                captured = matching.match(cursor, reference, items[:size], release_id=ident)
            assert all(r["status"] == "matched" for r in captured["results"])
            if iteration:
                timings[str(size)].append(captured["seconds"] | {"items_per_second": size / captured["seconds"]["total"]})
    return {"scope": "full", "release_id": ident, "seed": SEED, "repeats": 3, "warmup": 1,
            "selection": "seeded physical ordinals with accepted rows, ordered by ordinal; sizes are prefixes of the same 10000 inputs",
            "input_sha256": digest(items), "timings": timings}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("workload", "capture", "batch"))
    parser.add_argument("--workload", type=Path, default=Path("reports/phase2/search-workload.json"))
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--plans", type=Path)
    parser.add_argument("--prior", type=Path)
    parser.add_argument("--cache", type=Path, default=Path(".cache/inputs"))
    args = parser.parse_args()
    db = database.engine()
    try:
        if args.action == "workload":
            write_json(args.out, generate(db, 4))
        elif args.action == "batch":
            write_json(args.out, batch(db, args.cache))
        else:
            if args.plans is None:
                parser.error("capture requires --plans")
            data, _ = capture(db, args.url, json.loads(args.workload.read_text()), 3,
                              json.loads(args.prior.read_text()) if args.prior else None, args.plans)
            write_json(args.out, data)
            errors = [r for surface in data["latency"].values() for config in surface.values()
                      for r in config["warmup_errors"] + [r for run in config["runs"] for r in run if r["error"]]]
            if errors:
                raise SystemExit(f"benchmark captured {len(errors)} failed requests")
    finally:
        db.dispose()
    print(f"wrote {args.out}")
