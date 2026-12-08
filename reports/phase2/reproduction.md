# Phase 2 reproduction

Run from the repository root with the Phase 1 verified input cache and pinned tools. Use a fresh dedicated PostgreSQL database for full-scope experiments. Keep the same database for baseline and indexed searches. PostgreSQL data, search indexes, transient staging, sort files and WAL all require free space.

```sh
export PATH="$(brew --prefix postgresql@17)/bin:$PATH"
createdb -h 127.0.0.1 -p 55432 gvap_full
createdb -h 127.0.0.1 -p 55432 gvap_test
createdb -h 127.0.0.1 -p 55432 gvap_phase2_fixture
export GVAP_DATABASE_URL="postgresql+psycopg://$(id -un)@127.0.0.1:55432/gvap_full"
export GVAP_TEST_DATABASE_URL="postgresql+psycopg://$(id -un)@127.0.0.1:55432/gvap_test"
uv sync --locked
uv lock --check
uv run --locked pytest -q
uv run --locked alembic upgrade 0001_snapshot
env PGOPTIONS="-c work_mem=128MB -c maintenance_work_mem=256MB" \
  /usr/bin/time -lp .venv/bin/gvap ingest november --scope full --activate \
  --report reports/phase2/full-november.json
```

Start the loopback API in a second terminal with the same full database URL.

```sh
PGOPTIONS="-c statement_timeout=60s" uv run --locked uvicorn \
  gvap.api:create_app --factory --host 127.0.0.1 --port 8765 --no-access-log
```

Run these commands serially to minimize storage and CPU contention. Start with only the Phase 1 integrity indexes. Reuse the stored workload for both captures.

```sh
uv run --locked python scripts/benchmark_search.py workload \
  --out reports/phase2/search-workload.json
uv run --locked python scripts/benchmark_search.py capture \
  --out reports/phase2/search-baseline.json --plans reports/phase2/plans-baseline.json
env PGOPTIONS="-c maintenance_work_mem=256MB" uv run --locked alembic upgrade head
uv run --locked python scripts/benchmark_search.py capture \
  --prior reports/phase2/search-baseline.json \
  --out reports/phase2/search-indexed.json --plans reports/phase2/plans-indexed.json
uv run --locked python scripts/verify_full.py
uv run --locked python scripts/score_panel.py \
  --fixture-url "postgresql+psycopg://$(id -un)@127.0.0.1:55432/gvap_phase2_fixture"
uv run --locked python scripts/benchmark_search.py batch --out reports/phase2/batch.json
```

The sample fingerprint check reads 2,048 evenly spaced source ordinals and hashes selected content separately for the six release tables. The rerun also checks the catalog totals and the active pointer. Audit rows are read directly from the pinned raw VCF and checked against the FASTA. The score uses the already-frozen [panel v1.1](../../benchmarks/matching-panel-v1.1.json). Generate an independent copy with the command below. The [v1.0 preflight panel](../../benchmarks/matching-panel-v1.json) is retained for provenance. Its REF rejection case used a two-base anchor and included a one-base input that matched the first base. Version 1.1 uses a single-base FASTA-verified anchor and adds four nearby catalog positives. Version 1.1 is the scored version for both matchers.

```sh
uv run --locked python scripts/freeze_panel.py --version 1.1.0 \
  --output /tmp/gvap-matching-panel-v1.1.json
shasum -a 256 /tmp/gvap-matching-panel-v1.1.json benchmarks/matching-panel-v1.1.json
```

The search benchmark records three repeated one-client warm runs and one four-client warm run per surface. PostgreSQL latency includes local psycopg round-trip and result fetch for the parameterized query with release and alias resolution performed outside the measurement. HTTP latency includes query validation, connection checkout, release and alias resolution, ordered results and JSON transfer over loopback. PostgreSQL EXPLAIN statistics come from one representative per class and are captured outside the timed workload. Workload setup runs VACUUM ANALYZE on the search tables before baseline capture. The warm-cache protocol leaves operating-system and PostgreSQL caches in place. Query parameters, row order, limits, and SQL are shared across configurations. Ordered results are checked across drivers and configurations before timing. The final raw request samples include errors and timeouts when present.

Migration 0002 is reversible with `uv run --locked alembic downgrade 0001_snapshot`. Run downgrades on a dedicated experiment database when re-creating baseline measurements. The benchmark batch script uses the same callable and normalized lookup as `gvap match`, measures 100, 1,000 and 10,000 items, and excludes one-time reference verification from timed matching. Each size uses the prefix of the same deterministic allele batch.

Generate the human-readable summary from the checked machine artifacts with `uv run --locked python scripts/summarize_phase2.py`. The import disk sampler ran `date -u '+%FT%TZ'`, `df -k .`, and `du -sk .cache/pg17/base .cache/pg17/pg_wal` at 20-second intervals during retry. The storage artifact includes a pre-import sample from the first attempt and names the sampling limits.
