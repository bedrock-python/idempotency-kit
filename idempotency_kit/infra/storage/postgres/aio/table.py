"""The table that holds idempotency records next to the application's own."""

try:
    from sqlalchemy import JSON, Column, DateTime, Index, MetaData, String, Table, Text
except ImportError as e:
    raise ImportError(
        "idempotency_kit.infra.storage.postgres requires SQLAlchemy. "
        "Install it with: pip install idempotency-kit[postgres]"
    ) from e

from .....core.constants import MAX_KEY_LENGTH, MAX_OPERATION_LENGTH

DEFAULT_TABLE_NAME = "idempotency_records"


def idempotency_table(metadata: MetaData, name: str = DEFAULT_TABLE_NAME, *, schema: str | None = None) -> Table:
    """Define the records table on ``metadata``, so that Alembic's autogenerate creates it with the others.

    Args:
        metadata: The application's ``MetaData``, such as ``Base.metadata``
        name: Table name
        schema: Schema of the table; the metadata's own when omitted

    Returns:
        The table, to be given to ``PostgresTransactionalCoordinator``
    """
    return Table(
        name,
        metadata,
        Column("operation", String(MAX_OPERATION_LENGTH), primary_key=True),
        Column("idempotency_key", String(MAX_KEY_LENGTH), primary_key=True),
        # json, not jsonb: a replay returns what was stored, and nothing queries inside it.
        Column("result", JSON, nullable=False),
        Column("fingerprint", Text, nullable=True),
        Column("created_at", DateTime(timezone=True), nullable=False),
        Column("expires_at", DateTime(timezone=True), nullable=False),
        Index(f"ix_{name}_expires_at", "expires_at"),
        schema=schema,
    )
