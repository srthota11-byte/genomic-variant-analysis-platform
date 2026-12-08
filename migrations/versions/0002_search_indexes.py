"""Add measured access paths for source-record search."""
from alembic import op

revision = "0002_search_indexes"
down_revision = "0001_snapshot"
branch_labels = None
depends_on = None

INDEXES = (
    ("record_gene_release_symbol_ordinal_idx", "record_gene", "release_id, lower(source_symbol), ordinal"),
    ("source_identifier_release_kind_value_ordinal_idx", "source_identifier", "release_id, kind, value, ordinal"),
    ("source_record_release_normalized_idx", "source_record", "release_id, contig, pos, ref, alt, ordinal"),
)


def upgrade():
    for name, table, keys in INDEXES:
        op.execute(f"CREATE INDEX {name} ON {table} ({keys})")
    op.execute("ANALYZE record_gene")
    op.execute("ANALYZE source_identifier")
    op.execute("ANALYZE source_record")


def downgrade():
    for name, _, _ in reversed(INDEXES):
        op.execute(f"DROP INDEX {name}")
