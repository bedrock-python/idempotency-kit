"""Idempotency record and business rows in one PostgreSQL transaction."""

import hashlib
import logging
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, Literal, NamedTuple, TypeVar

from pydantic import ValidationError
from sqlalchemy import BigInteger, Connection, Table, delete, event, func, literal, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, AsyncSessionTransaction, AsyncTransaction
from sqlalchemy.orm import Session

from .....core.exceptions import (
    IdempotencyError,
    IdempotencyInProgressError,
    IdempotencyKeyCollisionError,
    IdempotencyKeyReuseError,
    IdempotencyValidationError,
)
from .....core.models.entities import IdempotencyIdentifiers, IdempotencyRecord
from .....core.protocols.adapter import ResultAdapter
from .....core.protocols.metrics import IdempotencyMetricsProtocol, NoOpIdempotencyMetrics
from .....core.services.domain import IdempotencyDomainService

T = TypeVar("T")

logger = logging.getLogger(__name__)

_IN_FLIGHT_MODES = ("wait", "raise")


class _Stored(NamedTuple):
    result: Any
    fingerprint: str | None


class PostgresTransactionalCoordinator:
    """Runs an action once per key, with the record in the same transaction as the action's own writes.

    ``AsyncIdempotencyCoordinator`` keeps its records in a store of its own, so the effect and
    the record can part ways in a crash or an outage. Here they are committed together or not at
    all, which holds for what the action writes through the same session or connection and for
    nothing else: a call to another service is not rolled back.

    The caller owns the transaction. Nothing is stored until it commits, and a second caller with
    the same key waits for that, on a transaction-level advisory lock.

    Args:
        table: The table from ``idempotency_table``.
        domain_service: Record factory and TTL bounds.
        metrics: Metrics collector for hits, misses, collisions, key reuse and latency.
        in_flight: What a second caller gets while the first one's transaction is open.
            ``"wait"`` (the default) waits for it to end, as long as PostgreSQL's
            ``lock_timeout`` allows; ``"raise"`` raises ``IdempotencyInProgressError`` at once.
    """

    def __init__(
        self,
        table: Table,
        domain_service: IdempotencyDomainService,
        *,
        metrics: IdempotencyMetricsProtocol | None = None,
        in_flight: Literal["wait", "raise"] = "wait",
    ) -> None:
        if in_flight not in _IN_FLIGHT_MODES:
            raise IdempotencyValidationError(f"in_flight must be one of {_IN_FLIGHT_MODES}, got {in_flight!r}")
        self._table = table
        self._svc = domain_service
        self._metrics = metrics or NoOpIdempotencyMetrics()
        self._in_flight = in_flight

    async def coordinate(
        self,
        connection: AsyncSession | AsyncConnection,
        operation: str,
        idempotency_key: str | None,
        ttl_seconds: int | None,
        adapter: ResultAdapter[T],
        action: Callable[..., Awaitable[T]],
        /,
        *args: Any,
        idempotency_fingerprint: str | None = None,
        **kwargs: Any,
    ) -> T:
        """Run the action and record its result in the transaction of ``connection``, or replay the record.

        Everything after the six positional-only arguments goes to the action, except
        ``idempotency_fingerprint``. The action has to write through the same ``connection``.
        It runs inside a savepoint: when it raises, its writes are undone with the reservation
        and the exception comes through, so a caller that handles it may still commit.

        The action must not commit. A commit would make its writes permanent before the record
        exists, so it is refused with ``IdempotencyError`` and the action's writes are undone; on an
        ``AsyncConnection`` that takes the whole transaction back.

        A ``None`` key means no idempotency: the action is simply run.

        Nothing degrades to an unprotected run. A database error, a result the adapter cannot
        encode and a record it cannot decode are all raised, database errors as SQLAlchemy's own,
        so that a retry on a serialization failure or a deadlock keeps working.

        Raises:
            IdempotencyValidationError: If the operation, the key or the result is invalid
            IdempotencyInvalidTTLError: If the TTL is outside the allowed range
            IdempotencyInProgressError: If another transaction holds the key and ``in_flight`` is ``"raise"``
            IdempotencyKeyReuseError: If the record was made for a request with a different fingerprint
            IdempotencyKeyCollisionError: If something wrote the record without going through the coordinator
            IdempotencyError: If the action commits, or the adapter cannot decode the stored result
        """
        if idempotency_key is None:
            return await action(*args, **kwargs)
        try:
            identifiers = IdempotencyIdentifiers(operation=operation, idempotency_key=idempotency_key)
        except ValidationError as e:
            raise IdempotencyValidationError(str(e), errors=e.errors()) from e
        operation, idempotency_key = identifiers.operation, identifiers.idempotency_key

        # Before the lock, so that replays of one key do not queue behind each other's transactions.
        stored = await self._find(connection, operation, idempotency_key)
        if stored is not None:
            return self._replay(stored, operation, idempotency_key, adapter, idempotency_fingerprint)

        async with connection.begin_nested() as savepoint:
            await self._lock(connection, operation, idempotency_key)
            # Again: the holder may have committed between the first read and the lock.
            stored = await self._find(connection, operation, idempotency_key)
            if stored is not None:
                return self._replay(stored, operation, idempotency_key, adapter, idempotency_fingerprint)
            self._metrics.record_miss(operation)
            with self._refuse_commit(savepoint, operation):
                result = await action(*args, **kwargs)
            record = self._svc.create_record(
                operation=operation,
                idempotency_key=idempotency_key,
                result=adapter.encode(result),
                ttl_minutes=None if ttl_seconds is None else max(1, ttl_seconds // 60),
                fingerprint=idempotency_fingerprint,
            )
            await self._save(connection, record)
        return result

    async def delete_expired(self, connection: AsyncSession | AsyncConnection, *, limit: int = 10_000) -> int:
        """Delete up to ``limit`` expired records and return how many went; the caller commits.

        PostgreSQL expires nothing on its own, so run it periodically. An expired record that is
        still there is never replayed.
        """
        columns = self._table.c
        expired = (
            select(columns.operation, columns.idempotency_key)
            .where(columns.expires_at <= datetime.now(UTC))
            .order_by(columns.expires_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        deleted = await connection.execute(
            delete(self._table)
            .where(tuple_(columns.operation, columns.idempotency_key).in_(expired))
            .returning(columns.operation)
        )
        return len(deleted.all())

    async def _find(
        self, connection: AsyncSession | AsyncConnection, operation: str, idempotency_key: str
    ) -> _Stored | None:
        """The live record under the key, as far as this transaction can see it."""
        start = time.perf_counter()
        columns = self._table.c
        try:
            found = await connection.execute(
                select(columns.result, columns.fingerprint).where(
                    columns.operation == operation,
                    columns.idempotency_key == idempotency_key,
                    columns.expires_at > datetime.now(UTC),
                )
            )
            row = found.one_or_none()
            return None if row is None else _Stored(row.result, row.fingerprint)
        finally:
            self._metrics.record_latency(operation, "get", time.perf_counter() - start)

    async def _lock(self, connection: AsyncSession | AsyncConnection, operation: str, idempotency_key: str) -> None:
        """Hold the key until the transaction ends, or until the savepoint is rolled back."""
        start = time.perf_counter()
        lock_id = literal(self._lock_id(operation, idempotency_key), BigInteger)
        try:
            if await connection.scalar(select(func.pg_try_advisory_xact_lock(lock_id))):
                return
            self._metrics.record_collision(operation)
            logger.info(
                "Idempotency key in flight",
                extra={"operation": operation, "idempotency_key": idempotency_key, "in_flight": self._in_flight},
            )
            if self._in_flight == "raise":
                raise IdempotencyInProgressError(operation, idempotency_key)
            await connection.execute(select(func.pg_advisory_xact_lock(lock_id)))
        finally:
            self._metrics.record_latency(operation, "reserve", time.perf_counter() - start)

    @staticmethod
    @contextmanager
    def _refuse_commit(savepoint: AsyncSessionTransaction | AsyncTransaction, operation: str) -> Iterator[None]:
        """Raise on a commit of the caller's transaction, before it reaches the database."""
        error = IdempotencyError(
            f"The action of {operation} tried to commit the transaction it was given. "
            "Only the caller commits, once the record is in it."
        )

        def on_session_commit(session: Session) -> None:
            # Also fired for the release of a savepoint the action opened itself, which is fine.
            if session.get_nested_transaction() is savepoint.sync_transaction:
                raise error

        def on_connection_commit(connection: Connection) -> None:
            # A commit that raises leaves SQLAlchemy's transaction inactive, and an inactive one goes back
            # to the pool without a rollback, with the action's writes still pending on it.
            connection.dialect.do_rollback(connection.connection)
            raise error

        listener: tuple[Any, str, Callable[..., None]]
        if isinstance(savepoint, AsyncSessionTransaction):
            listener = (savepoint.session.sync_session, "before_commit", on_session_commit)
        else:
            listener = (savepoint.connection.sync_connection, "commit", on_connection_commit)
        event.listen(*listener)
        try:
            yield
        finally:
            event.remove(*listener)

    def _lock_id(self, operation: str, idempotency_key: str) -> int:
        # Neither identifier can hold a colon, so the joined name is unambiguous.
        name = f"{self._table.fullname}:{operation}:{idempotency_key}"
        return int.from_bytes(hashlib.blake2b(name.encode(), digest_size=8).digest(), signed=True)

    async def _save(self, connection: AsyncSession | AsyncConnection, record: IdempotencyRecord) -> None:
        """Insert the record, or write it over an expired one."""
        start = time.perf_counter()
        columns = self._table.c
        statement = insert(self._table).values(
            operation=record.operation,
            idempotency_key=record.idempotency_key,
            result=record.result,
            fingerprint=record.fingerprint,
            created_at=record.created_at,
            expires_at=record.expires_at,
        )
        new = statement.excluded
        statement = statement.on_conflict_do_update(
            index_elements=[columns.operation, columns.idempotency_key],
            set_={name: new[name] for name in ("result", "fingerprint", "created_at", "expires_at")},
            where=columns.expires_at <= record.created_at,
        )
        try:
            written = await connection.execute(statement.returning(columns.operation))
            if written.one_or_none() is None:
                raise IdempotencyKeyCollisionError(record.operation, record.idempotency_key)
        finally:
            self._metrics.record_latency(record.operation, "save", time.perf_counter() - start)

    def _replay(
        self, stored: _Stored, operation: str, idempotency_key: str, adapter: ResultAdapter[T], fingerprint: str | None
    ) -> T:
        """Decode the stored result, after checking that it belongs to the same request."""
        if fingerprint is not None and stored.fingerprint is not None and stored.fingerprint != fingerprint:
            self._metrics.record_error(operation, "key_reuse")
            raise IdempotencyKeyReuseError(operation, idempotency_key, stored.fingerprint, fingerprint)
        try:
            result = adapter.decode(stored.result)
        except Exception as e:
            # Running the action again would repeat an effect that is already committed.
            self._metrics.record_error(operation, "decode_error")
            raise IdempotencyError(f"Cannot decode the stored result for {operation}:{idempotency_key}") from e
        self._metrics.record_hit(operation)
        return result
