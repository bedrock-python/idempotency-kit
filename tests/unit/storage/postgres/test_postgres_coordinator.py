"""What PostgresTransactionalCoordinator decides before it talks to the database."""

from unittest.mock import AsyncMock

import pytest
from sqlalchemy import MetaData
from sqlalchemy.ext.asyncio import AsyncSession

from idempotency_kit import IdempotencyDomainService, IdempotencyValidationError, JsonResultAdapter
from idempotency_kit.infra.storage.postgres.aio import PostgresTransactionalCoordinator, idempotency_table


def test__idempotency_table__name_and_schema__defines_table_on_metadata() -> None:
    # Arrange
    metadata = MetaData()

    # Act
    table = idempotency_table(metadata, "processed", schema="app")

    # Assert
    assert metadata.tables["app.processed"] is table
    assert [column.name for column in table.primary_key] == ["operation", "idempotency_key"]


def test__postgres_coordinator__unknown_in_flight_mode__raises_validation_error() -> None:
    # Arrange
    table = idempotency_table(MetaData())

    # Act / Assert
    with pytest.raises(IdempotencyValidationError, match="in_flight"):
        PostgresTransactionalCoordinator(table, IdempotencyDomainService(), in_flight="run")  # type: ignore[arg-type]


async def test__postgres_coordinator__no_key__runs_action_without_database() -> None:
    # Arrange
    coordinator = PostgresTransactionalCoordinator(idempotency_table(MetaData()), IdempotencyDomainService())
    session = AsyncMock(spec=AsyncSession)
    action = AsyncMock(return_value=1)

    # Act
    result = await coordinator.coordinate(session, "op", None, None, JsonResultAdapter(), action, "a", b=2)

    # Assert
    assert result == 1
    action.assert_awaited_once_with("a", b=2)
    assert session.mock_calls == []


@pytest.mark.parametrize("key", ["", "a:b", "x" * 256], ids=["empty", "colon", "too_long"])
async def test__postgres_coordinator__invalid_key__raises_before_action(key: str) -> None:
    # Arrange
    coordinator = PostgresTransactionalCoordinator(idempotency_table(MetaData()), IdempotencyDomainService())
    action = AsyncMock()

    # Act
    with pytest.raises(IdempotencyValidationError):
        await coordinator.coordinate(AsyncMock(spec=AsyncSession), "op", key, None, JsonResultAdapter(), action)

    # Assert
    action.assert_not_awaited()


def test__postgres_coordinator__lock_id__fits_bigint_and_tells_tables_and_keys_apart() -> None:
    # Arrange
    service = IdempotencyDomainService()
    first = PostgresTransactionalCoordinator(idempotency_table(MetaData(), "a"), service)
    second = PostgresTransactionalCoordinator(idempotency_table(MetaData(), "b"), service)

    # Act
    ids = {first._lock_id("op", "1"), first._lock_id("op", "2"), first._lock_id("op2", "1"), second._lock_id("op", "1")}

    # Assert
    assert len(ids) == 4
    assert all(-(2**63) <= lock_id < 2**63 for lock_id in ids)
