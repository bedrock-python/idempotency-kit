"""PostgresTransactionalCoordinator against a real PostgreSQL."""

import asyncio
import sys
from collections.abc import AsyncGenerator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from pydantic import BaseModel
from sqlalchemy import Column, Integer, MetaData, Table, Text, func, insert, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError, InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, create_async_engine
from testcontainers.postgres import PostgresContainer

from idempotency_kit import (
    IdempotencyDomainService,
    IdempotencyError,
    IdempotencyInProgressError,
    IdempotencyKeyCollisionError,
    IdempotencyKeyReuseError,
    IdempotencyValidationError,
    JsonResultAdapter,
    PydanticResultAdapter,
    VoidResultAdapter,
)
from idempotency_kit.infra.storage.postgres.aio import PostgresTransactionalCoordinator, idempotency_table

metadata = MetaData()
records = idempotency_table(metadata)
orders = Table("orders", metadata, Column("id", Integer, primary_key=True), Column("item", Text, unique=True))

JSON = JsonResultAdapter()


class OrderDTO(BaseModel):
    id: int


@pytest_asyncio.fixture(
    params=[
        "asyncpg",
        pytest.param(
            "psycopg",
            marks=pytest.mark.skipif(sys.platform == "win32", reason="psycopg refuses Windows' default event loop"),
        ),
    ]
)
async def engine(request: pytest.FixtureRequest, postgres_container: PostgresContainer) -> AsyncGenerator[AsyncEngine]:
    engine = create_async_engine(postgres_container.get_connection_url(driver=request.param), pool_size=12)
    async with engine.begin() as connection:
        await connection.run_sync(metadata.drop_all)
        await connection.run_sync(metadata.create_all)
    yield engine
    await engine.dispose()


@pytest.fixture
def coordinator() -> PostgresTransactionalCoordinator:
    return PostgresTransactionalCoordinator(records, IdempotencyDomainService())


def create_order(session: AsyncSession, item: str = "book") -> Callable[[], Awaitable[dict[str, Any]]]:
    async def action() -> dict[str, Any]:
        order_id = await session.scalar(insert(orders).values(item=item).returning(orders.c.id))
        return {"id": order_id}

    return action


async def count(engine: AsyncEngine, table: Table) -> int:
    async with engine.connect() as connection:
        return await connection.scalar(select(func.count()).select_from(table)) or 0


async def test__postgres_coordinator__repeat_after_commit__replays_result(
    engine: AsyncEngine, coordinator: PostgresTransactionalCoordinator
) -> None:
    # Arrange
    async with AsyncSession(engine) as session, session.begin():
        first = await coordinator.coordinate(session, "order.create", "k", None, JSON, create_order(session))

    # Act
    async with AsyncSession(engine) as session, session.begin():
        second = await coordinator.coordinate(session, "order.create", "k", None, JSON, create_order(session, "other"))

    # Assert
    assert second == first
    assert await count(engine, orders) == 1


async def test__postgres_coordinator__plain_connection__replays_result(
    engine: AsyncEngine, coordinator: PostgresTransactionalCoordinator
) -> None:
    # Arrange
    async def action(connection: Any) -> dict[str, Any]:
        return {"id": await connection.scalar(insert(orders).values(item="book").returning(orders.c.id))}

    # Act
    results = []
    for _ in range(2):
        async with engine.begin() as connection:
            results.append(await coordinator.coordinate(connection, "op", "k", None, JSON, action, connection))

    # Assert
    assert results[0] == results[1]
    assert await count(engine, orders) == 1


async def test__postgres_coordinator__caller_rolls_back__leaves_neither_order_nor_record(
    engine: AsyncEngine, coordinator: PostgresTransactionalCoordinator
) -> None:
    # Act
    async with AsyncSession(engine) as session:
        await coordinator.coordinate(session, "order.create", "k", None, JSON, create_order(session))
        await session.rollback()

    # Assert
    assert (await count(engine, orders), await count(engine, records)) == (0, 0)


async def test__postgres_coordinator__action_fails_and_caller_commits__undoes_its_writes(
    engine: AsyncEngine, coordinator: PostgresTransactionalCoordinator
) -> None:
    # Arrange
    async def half_done(session: AsyncSession) -> None:
        await session.execute(insert(orders).values(item="half"))
        raise RuntimeError("card declined")

    # Act
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(insert(orders).values(item="before"))
        with pytest.raises(RuntimeError, match="card declined"):
            await coordinator.coordinate(session, "op", "k", None, JSON, half_done, session)

    # Assert
    async with engine.connect() as connection:
        assert (await connection.scalars(select(orders.c.item))).all() == ["before"]
    assert await count(engine, records) == 0


async def test__postgres_coordinator__action_commits_session__raises_and_keeps_nothing(
    engine: AsyncEngine, coordinator: PostgresTransactionalCoordinator
) -> None:
    # Arrange
    async def commits(session: AsyncSession) -> int:
        await session.execute(insert(orders).values(item="book"))
        await session.commit()
        return 1

    # Act
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(insert(orders).values(item="before"))
        with pytest.raises(IdempotencyError, match="tried to commit"):
            await coordinator.coordinate(session, "op", "k", None, JSON, commits, session)

    # Assert
    async with engine.connect() as connection:
        assert (await connection.scalars(select(orders.c.item))).all() == ["before"]
    assert await count(engine, records) == 0


async def test__postgres_coordinator__action_commits_connection__raises_and_keeps_nothing(
    engine: AsyncEngine, coordinator: PostgresTransactionalCoordinator
) -> None:
    # Arrange
    async def commits(connection: AsyncConnection) -> int:
        await connection.execute(insert(orders).values(item="book"))
        await connection.commit()
        return 1

    # Act
    async with engine.connect() as connection:
        with pytest.raises(IdempotencyError, match="tried to commit"):
            await coordinator.coordinate(connection, "op", "k", None, JSON, commits, connection)
        with pytest.raises(InvalidRequestError):
            await connection.execute(insert(orders).values(item="after"))

    # Assert
    assert (await count(engine, orders), await count(engine, records)) == (0, 0)


async def test__postgres_coordinator__action_uses_its_own_savepoint__is_allowed(
    engine: AsyncEngine, coordinator: PostgresTransactionalCoordinator
) -> None:
    # Arrange
    async def with_savepoint(session: AsyncSession) -> int:
        async with session.begin_nested():
            await session.execute(insert(orders).values(item="book"))
        return 1

    # Act
    async with AsyncSession(engine) as session, session.begin():
        await coordinator.coordinate(session, "op", "k", None, JSON, with_savepoint, session)

    # Assert
    assert (await count(engine, orders), await count(engine, records)) == (1, 1)


@pytest.mark.parametrize(("caller_commits", "rows"), [(True, 1), (False, 0)], ids=["commit", "rollback"])
async def test__postgres_coordinator__committing_action_in_a_joined_session__follows_the_caller(
    engine: AsyncEngine, coordinator: PostgresTransactionalCoordinator, caller_commits: bool, rows: int
) -> None:
    # Arrange
    async def commits(outer: AsyncSession) -> int:
        async with AsyncSession(await outer.connection(), join_transaction_mode="create_savepoint") as session:
            await session.execute(insert(orders).values(item="book"))
            await session.commit()
        return 1

    # Act
    async with AsyncSession(engine) as session:
        await coordinator.coordinate(session, "op", "k", None, JSON, commits, session)
        await (session.commit() if caller_commits else session.rollback())

    # Assert
    assert (await count(engine, orders), await count(engine, records)) == (rows, rows)


async def test__postgres_coordinator__constraint_violation_in_action__transaction_stays_usable(
    engine: AsyncEngine, coordinator: PostgresTransactionalCoordinator
) -> None:
    # Arrange
    async with engine.begin() as connection:
        await connection.execute(insert(orders).values(item="taken"))

    # Act
    async with AsyncSession(engine) as session, session.begin():
        with pytest.raises(IntegrityError):
            await coordinator.coordinate(session, "op", "k", None, JSON, create_order(session, "taken"))
        result = await coordinator.coordinate(session, "op", "k", None, JSON, create_order(session, "free"))

    # Assert
    assert result["id"]
    assert (await count(engine, orders), await count(engine, records)) == (2, 1)


async def test__postgres_coordinator__concurrent_callers__run_action_once(
    engine: AsyncEngine, coordinator: PostgresTransactionalCoordinator
) -> None:
    # Arrange
    runs = 0

    async def call() -> dict[str, Any]:
        async with AsyncSession(engine) as session, session.begin():

            async def action() -> dict[str, Any]:
                nonlocal runs
                runs += 1
                await asyncio.sleep(0.2)
                return {"id": runs}

            return await coordinator.coordinate(session, "op", "k", None, JSON, action)

    # Act
    results = await asyncio.gather(*(call() for _ in range(10)))

    # Assert
    assert runs == 1
    assert results == [{"id": 1}] * 10


async def test__postgres_coordinator__holder_rolls_back__waiter_runs_action(
    engine: AsyncEngine, coordinator: PostgresTransactionalCoordinator
) -> None:
    # Arrange
    async with AsyncSession(engine) as holder, AsyncSession(engine) as waiter:
        await coordinator.coordinate(holder, "op", "k", None, JSON, create_order(holder, "holder"))
        waiting = asyncio.create_task(
            coordinator.coordinate(waiter, "op", "k", None, JSON, create_order(waiter, "waiter"))
        )
        await asyncio.sleep(0.2)
        assert not waiting.done()

        # Act
        await holder.rollback()
        await asyncio.wait_for(waiting, 5)
        await waiter.commit()

    # Assert
    async with engine.connect() as connection:
        assert (await connection.scalars(select(orders.c.item))).all() == ["waiter"]


async def test__postgres_coordinator__raise_mode_and_open_holder__raises_in_progress(engine: AsyncEngine) -> None:
    # Arrange
    coordinator = PostgresTransactionalCoordinator(records, IdempotencyDomainService(), in_flight="raise")
    async with AsyncSession(engine) as holder, AsyncSession(engine) as second:
        await coordinator.coordinate(holder, "op", "k", None, JSON, create_order(holder))

        # Act / Assert
        with pytest.raises(IdempotencyInProgressError):
            await coordinator.coordinate(second, "op", "k", None, JSON, create_order(second))
        await holder.commit()
        assert await coordinator.coordinate(second, "op", "k", None, JSON, create_order(second))


async def test__postgres_coordinator__raise_mode_and_two_open_replays__both_get_result(engine: AsyncEngine) -> None:
    # Arrange
    coordinator = PostgresTransactionalCoordinator(records, IdempotencyDomainService(), in_flight="raise")
    async with AsyncSession(engine) as session, session.begin():
        stored = await coordinator.coordinate(session, "op", "k", None, JSON, create_order(session))

    # Act
    async with AsyncSession(engine) as one, AsyncSession(engine) as two:
        replays = [await coordinator.coordinate(s, "op", "k", None, JSON, create_order(s)) for s in (one, two)]

    # Assert
    assert replays == [stored, stored]


async def test__postgres_coordinator__lock_timeout__bounds_the_wait(
    engine: AsyncEngine, coordinator: PostgresTransactionalCoordinator
) -> None:
    # Arrange
    async with AsyncSession(engine) as holder, AsyncSession(engine) as waiter:
        await coordinator.coordinate(holder, "op", "k", None, JSON, create_order(holder))
        await waiter.execute(text("SET LOCAL lock_timeout = '100ms'"))

        # Act / Assert
        with pytest.raises(DBAPIError, match="lock timeout"):
            await coordinator.coordinate(waiter, "op", "k", None, JSON, create_order(waiter))


async def test__postgres_coordinator__repeatable_read_and_concurrent_commit__fails_instead_of_running_twice(
    engine: AsyncEngine, coordinator: PostgresTransactionalCoordinator
) -> None:
    # Arrange
    snapshots = engine.execution_options(isolation_level="REPEATABLE READ")
    async with AsyncSession(engine) as holder, AsyncSession(snapshots) as waiter:
        await coordinator.coordinate(holder, "op", "k", None, JSON, create_order(holder, "holder"))
        waiting = asyncio.create_task(
            coordinator.coordinate(waiter, "op", "k", None, JSON, create_order(waiter, "waiter"))
        )
        await asyncio.sleep(0.2)
        await holder.commit()

        # Act / Assert
        with pytest.raises(DBAPIError, match="could not serialize"):
            await asyncio.wait_for(waiting, 5)
    assert await count(engine, orders) == 1


async def test__postgres_coordinator__different_fingerprint__raises_key_reuse(
    engine: AsyncEngine, coordinator: PostgresTransactionalCoordinator
) -> None:
    # Arrange
    async with AsyncSession(engine) as session, session.begin():
        await coordinator.coordinate(
            session, "op", "k", None, JSON, create_order(session), idempotency_fingerprint="one"
        )

        # Act / Assert
        with pytest.raises(IdempotencyKeyReuseError):
            await coordinator.coordinate(
                session, "op", "k", None, JSON, create_order(session), idempotency_fingerprint="two"
            )


async def test__postgres_coordinator__expired_record__runs_again_and_replaces_it(
    engine: AsyncEngine, coordinator: PostgresTransactionalCoordinator
) -> None:
    # Arrange
    async with AsyncSession(engine) as session, session.begin():
        await coordinator.coordinate(session, "op", "k", None, JSON, create_order(session, "one"))
        await session.execute(update(records).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))

    # Act
    async with AsyncSession(engine) as session, session.begin():
        second = await coordinator.coordinate(session, "op", "k", None, JSON, create_order(session, "two"))
        replay = await coordinator.coordinate(session, "op", "k", None, JSON, create_order(session, "three"))

    # Assert
    assert replay == second
    assert (await count(engine, orders), await count(engine, records)) == (2, 1)


async def test__postgres_coordinator__delete_expired__keeps_live_records_and_the_limit(
    engine: AsyncEngine, coordinator: PostgresTransactionalCoordinator
) -> None:
    # Arrange
    async def nothing() -> None:
        return None

    async with AsyncSession(engine) as session, session.begin():
        for key in "abc":
            await coordinator.coordinate(session, "op", key, None, VoidResultAdapter(), nothing)
        await session.execute(
            update(records)
            .where(records.c.idempotency_key != "c")
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )

    # Act
    async with engine.begin() as connection:
        deleted = [await coordinator.delete_expired(connection, limit=1) for _ in range(3)]

    # Assert
    assert deleted == [1, 1, 0]
    async with engine.connect() as connection:
        assert (await connection.scalars(select(records.c.idempotency_key))).all() == ["c"]


async def test__postgres_coordinator__void_result__replays_none(
    engine: AsyncEngine, coordinator: PostgresTransactionalCoordinator
) -> None:
    # Arrange
    runs = 0

    async def action() -> None:
        nonlocal runs
        runs += 1

    # Act
    for _ in range(2):
        async with AsyncSession(engine) as session, session.begin():
            await coordinator.coordinate(session, "op", "k", None, VoidResultAdapter(), action)

    # Assert
    assert runs == 1


async def test__postgres_coordinator__result_cannot_be_encoded__undoes_the_action(
    engine: AsyncEngine, coordinator: PostgresTransactionalCoordinator
) -> None:
    # Arrange
    async def returns_none(session: AsyncSession) -> Any:
        await session.execute(insert(orders).values(item="book"))

    # Act
    async with AsyncSession(engine) as session, session.begin():
        with pytest.raises(IdempotencyValidationError):
            await coordinator.coordinate(
                session, "op", "k", None, PydanticResultAdapter(OrderDTO), returns_none, session
            )

    # Assert
    assert (await count(engine, orders), await count(engine, records)) == (0, 0)


async def test__postgres_coordinator__stored_result_cannot_be_decoded__raises_instead_of_running(
    engine: AsyncEngine, coordinator: PostgresTransactionalCoordinator
) -> None:
    # Arrange
    async with AsyncSession(engine) as session, session.begin():
        await coordinator.coordinate(session, "op", "k", None, JSON, create_order(session, "one"))
        await session.execute(update(records).values(result={"renamed": 1}))

        # Act / Assert
        with pytest.raises(IdempotencyError, match="Cannot decode"):
            await coordinator.coordinate(
                session, "op", "k", None, PydanticResultAdapter(OrderDTO), create_order(session, "two")
            )
    assert await count(engine, orders) == 1


async def test__postgres_coordinator__record_written_behind_its_back__raises_collision(
    engine: AsyncEngine, coordinator: PostgresTransactionalCoordinator
) -> None:
    # Arrange
    async def writes_the_record(session: AsyncSession) -> int:
        now = datetime.now(UTC)
        await session.execute(
            insert(records).values(
                operation="op", idempotency_key="k", result=0, created_at=now, expires_at=now + timedelta(hours=1)
            )
        )
        return 1

    # Act / Assert
    async with AsyncSession(engine) as session, session.begin():
        with pytest.raises(IdempotencyKeyCollisionError):
            await coordinator.coordinate(session, "op", "k", None, JSON, writes_the_record, session)
