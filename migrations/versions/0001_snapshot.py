"""Create the versioned ClinVar snapshot schema."""
from alembic import op

revision = "0001_snapshot"
down_revision = None
branch_labels = None
depends_on = None

TABLES = {
    "reference_assembly": """
        accession text PRIMARY KEY,
        name text NOT NULL
    """,
    "reference_contig": """
        assembly text NOT NULL REFERENCES reference_assembly(accession),
        accession text NOT NULL,
        chromosome text NOT NULL,
        length integer NOT NULL CHECK (length > 0),
        aliases text[] NOT NULL,
        PRIMARY KEY (assembly, accession),
        UNIQUE (assembly, chromosome)
    """,
    "dataset_release": """
        id text PRIMARY KEY,
        assembly text NOT NULL REFERENCES reference_assembly(accession),
        scope text NOT NULL CHECK (scope IN ('smoke', 'full', 'test')),
        source_date date NOT NULL,
        validated_at timestamptz,
        provenance jsonb NOT NULL,
        metrics jsonb NOT NULL DEFAULT '{}',
        UNIQUE (id, assembly)
    """,
    "active_release": """
        singleton boolean PRIMARY KEY CHECK (singleton),
        release_id text NOT NULL REFERENCES dataset_release(id),
        previous_id text REFERENCES dataset_release(id),
        changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        CHECK (release_id IS DISTINCT FROM previous_id)
    """,
    "normalized_variant": """
        release_id text NOT NULL,
        assembly text NOT NULL,
        contig text NOT NULL,
        pos integer NOT NULL CHECK (pos > 0),
        ref text NOT NULL CHECK (ref ~ '^[ACGT]+$'),
        alt text NOT NULL CHECK (alt ~ '^[ACGT]+$' AND alt <> ref),
        FOREIGN KEY (release_id, assembly) REFERENCES dataset_release(id, assembly),
        FOREIGN KEY (assembly, contig) REFERENCES reference_contig(assembly, accession),
        PRIMARY KEY (release_id, contig, pos, ref, alt)
    """,
    "source_record": """
        release_id text NOT NULL,
        ordinal bigint NOT NULL CHECK (ordinal > 0),
        original_chrom text NOT NULL,
        original_pos integer NOT NULL CHECK (original_pos > 0),
        original_ref text NOT NULL,
        original_alt text NOT NULL,
        original_id text NOT NULL,
        contig text NOT NULL,
        pos integer NOT NULL,
        ref text NOT NULL,
        alt text NOT NULL,
        PRIMARY KEY (release_id, ordinal),
        FOREIGN KEY (release_id, contig, pos, ref, alt)
          REFERENCES normalized_variant(release_id, contig, pos, ref, alt)
    """,
    "gene": """
        gene_id text NOT NULL CHECK (gene_id ~ '^[0-9]+$'),
        source_symbol text NOT NULL CHECK (source_symbol <> ''),
        PRIMARY KEY (gene_id, source_symbol)
    """,
    "record_gene": """
        release_id text NOT NULL,
        ordinal bigint NOT NULL,
        gene_id text NOT NULL,
        source_symbol text NOT NULL,
        PRIMARY KEY (release_id, ordinal, gene_id, source_symbol),
        FOREIGN KEY (release_id, ordinal) REFERENCES source_record(release_id, ordinal),
        FOREIGN KEY (gene_id, source_symbol) REFERENCES gene(gene_id, source_symbol)
    """,
    "source_identifier": """
        release_id text NOT NULL,
        ordinal bigint NOT NULL,
        kind text NOT NULL CHECK (kind IN ('variation_id', 'allele_id', 'rs')),
        value text NOT NULL CHECK (value ~ '^[0-9]+$'),
        PRIMARY KEY (release_id, ordinal, kind, value),
        FOREIGN KEY (release_id, ordinal) REFERENCES source_record(release_id, ordinal)
    """,
    "annotation": """
        release_id text NOT NULL,
        ordinal bigint NOT NULL,
        field text NOT NULL,
        value text NOT NULL,
        PRIMARY KEY (release_id, ordinal, field),
        FOREIGN KEY (release_id, ordinal) REFERENCES source_record(release_id, ordinal)
    """,
    "evidence_link": """
        release_id text NOT NULL,
        ordinal bigint NOT NULL,
        field text NOT NULL CHECK (field IN ('CLNSIGSCV', 'ONCSCV', 'SCISCV')),
        accession text NOT NULL CHECK (accession ~ '^SCV[0-9]+([.][0-9]+)?$'),
        PRIMARY KEY (release_id, ordinal, field, accession),
        FOREIGN KEY (release_id, ordinal, field) REFERENCES annotation(release_id, ordinal, field)
    """,
}


def upgrade():
    for table, definition in TABLES.items():
        op.execute(f"CREATE TABLE {table} ({definition})")


def downgrade():
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE {table}")
