# In your PostgreSQL transaction

`PostgresTransactionalCoordinator` keeps the idempotency record in the same database, and the
same transaction, as the rows the action writes. They are committed together or not at all, so
there is no moment at which the order exists and its key does not.

Use it when the effect is a write to PostgreSQL. When the effect is a call to another service, it
cannot help: a charge is not rolled back with the transaction. Use
[`AsyncIdempotencyCoordinator`](user_guide.md) for that, or write an outbox row in the action.

```bash
pip install idempotency-kit[postgres] asyncpg
```

It takes SQLAlchemy 2's `AsyncSession` or `AsyncConnection`, on any asyncio driver for PostgreSQL;
asyncpg and psycopg 3 are tested.

## Wiring

Define the table on your own metadata and create it with a migration. Alembic's autogenerate sees
it like any other table.

```python
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from idempotency_kit import IdempotencyDomainService, PydanticResultAdapter, fingerprint_of
from idempotency_kit.infra.storage.postgres.aio import PostgresTransactionalCoordinator, idempotency_table

idempotency_records = idempotency_table(Base.metadata)

coordinator = PostgresTransactionalCoordinator(idempotency_records, IdempotencyDomainService())


async def create_order(session: AsyncSession, dto: CreateOrderDTO) -> OrderDTO:
    order = Order(item=dto.item)
    session.add(order)
    await session.flush()
    return OrderDTO(id=order.id, item=order.item)


async def handle(sessions: async_sessionmaker[AsyncSession], dto: CreateOrderDTO, key: str | None) -> OrderDTO:
    async with sessions.begin() as session:
        return await coordinator.coordinate(
            session,
            "order.create",
            key,
            3600,                            # ttl_seconds, or None for the service default
            PydanticResultAdapter(OrderDTO),
            create_order,
            session,                         # from here on, arguments for the action
            dto,
            idempotency_fingerprint=fingerprint_of(dto=dto),
        )
```

The transaction is yours. Nothing is stored until it commits, and if you roll it back the next call
runs the action again. The action has to write through the session you passed: what it writes
through another one is not covered. It must not commit either; see [below](#when-the-action-commits).

## What a caller gets

| Situation | Result |
|---|---|
| the key is new | the action runs, and the record is written after it |
| the key has a committed record | the stored result; the action does not run |
| another transaction holds the key, `in_flight="wait"` (default) | waits for it to end, then the stored result if it committed, or a run of its own if it did not |
| another transaction holds the key, `in_flight="raise"` | `IdempotencyInProgressError` at once |
| the record has a different fingerprint | `IdempotencyKeyReuseError` |
| the action commits the transaction | `IdempotencyError`, and its writes are undone |
| the action raises | its writes are undone and the exception comes through |
| the key is `None` | the action runs, and nothing is recorded |

The action runs in a savepoint. If it fails and you handle the exception, the rest of your
transaction can still be committed, without a half-done order and without a record for it.

There is no lease here and nothing to renew. The key is held by a transaction-level advisory lock,
which PostgreSQL releases when the transaction ends, also when the process dies.

Nothing degrades to an unprotected run either. Database errors come through as SQLAlchemy raises
them, and a stored result that the adapter can no longer decode raises `IdempotencyError`: running
the action again would repeat an effect that is already committed.

## When the action commits

A service function often ends with `await session.commit()`. Under the coordinator that would make
its rows permanent before the record exists, and the next call would make them again. So the commit
is refused: you get `IdempotencyError`, and nothing of the action is kept. On an `AsyncConnection`
the rest of your transaction is rolled back too, and has to be started again.

Move the commit out to the caller if the function is yours to change. If it is not, give it a session
of its own that joins the transaction, and its commit only releases a savepoint:

```python
async def action() -> OrderDTO:
    async with AsyncSession(
        await session.connection(), join_transaction_mode="create_savepoint", expire_on_commit=False
    ) as inner:
        return await create_order_and_commit(inner, dto)
```

Your own commit, after `coordinate` returns, is still the one that counts. `after_commit` hooks on the
inner session run before it, so nothing that talks to the outside world belongs in them.

## Things to set up

**Bound the wait.** A waiting caller holds its database connection until the first transaction
ends. Set PostgreSQL's `lock_timeout`, for the role or per transaction, and keep slow calls to other
services out of the action, or a burst of duplicates can use up the pool:

```python
await session.execute(text("SET LOCAL lock_timeout = '5s'"))
```

**Delete expired records.** PostgreSQL expires nothing on its own. An expired record is never
replayed, but it stays in the table until something removes it. Run this from a periodic job until
it returns 0:

```python
async with sessions.begin() as session:
    deleted = await coordinator.delete_expired(session, limit=10_000)
```

**Know your isolation level.** `READ COMMITTED`, PostgreSQL's default, gives the behaviour above.
Under `REPEATABLE READ` and `SERIALIZABLE` a waiter cannot see the record committed while it
waited, so its transaction fails with a serialization error instead of running the action twice.
Retry the transaction, as those levels require anyway, and it gets the stored result.
