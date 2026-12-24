"""Cancellation after the action has returned: the result is saved first, then the cancellation goes through."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fakeredis import FakeAsyncRedis as AsyncRedisClient

from idempotency_kit import (
    AsyncIdempotencyCoordinator,
    IdempotencyDomainService,
    IdempotencyMetricsProtocol,
    IdempotencyRecord,
    JsonResultAdapter,
)
from idempotency_kit.core.constants import InFlightMode
from idempotency_kit.infra.storage.redis.aio import RedisAsyncIdempotencyRepository

COORDINATOR_MODULE = "idempotency_kit.core.services.aio.coordinator"


class _SlowRenewalRepository(RedisAsyncIdempotencyRepository):
    """A renewal that is already on the wire: it lands 0.3 s later even if the caller stops waiting for it."""

    async def replace(self, record: IdempotencyRecord) -> None:
        if record.is_pending:
            await asyncio.shield(self._land_later(record))
            return
        await super().replace(record)

    async def _land_later(self, record: IdempotencyRecord) -> None:
        await asyncio.sleep(0.3)
        await super().replace(record)


class _SlowSaveRepository(RedisAsyncIdempotencyRepository):
    """The result takes ``delay`` seconds on its way to the store."""

    delay = 0.2

    async def replace(self, record: IdempotencyRecord) -> None:
        await asyncio.sleep(self.delay)
        await super().replace(record)

    async def save(self, record: IdempotencyRecord) -> None:
        if not record.is_pending:
            await asyncio.sleep(self.delay)
        await super().save(record)


class _HangingSaveRepository(_SlowSaveRepository):
    delay = 60


async def _finished_action() -> str:
    return "charged"


def _other_tasks() -> set[asyncio.Task[Any]]:
    return asyncio.all_tasks() - {asyncio.current_task()}


@pytest.mark.asyncio
@pytest.mark.parametrize("in_flight", ["wait", "raise", "run"])
@pytest.mark.parametrize("cancellations", [1, 3])
async def test__coordinator__cancelled_while_the_result_is_saved__saves_it_and_the_retry_replays(
    fake_redis: AsyncRedisClient, in_flight: InFlightMode, cancellations: int
) -> None:
    """The action has completed, so losing its result would make the retry run it again."""
    # Arrange
    coordinator = AsyncIdempotencyCoordinator(
        _SlowSaveRepository(fake_redis), IdempotencyDomainService(), in_flight=in_flight
    )
    retry_action = AsyncMock(return_value="charged twice")

    # Act
    task = asyncio.create_task(coordinator.coordinate("op", "key", 600, JsonResultAdapter(), _finished_action))
    for _ in range(cancellations):
        await asyncio.sleep(0.02)
        task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    leftovers = _other_tasks()
    retried = await coordinator.coordinate("op", "key", 600, JsonResultAdapter(), retry_action)

    # Assert
    assert leftovers == set()
    assert retried == "charged"
    retry_action.assert_not_awaited()


@pytest.mark.asyncio
async def test__coordinator__cancelled_while_a_renewal_is_on_its_way__saves_the_result_after_it(
    fake_redis: AsyncRedisClient,
) -> None:
    # Arrange
    repository = _SlowRenewalRepository(fake_redis)
    coordinator = AsyncIdempotencyCoordinator(repository, IdempotencyDomainService(), in_flight_lease_seconds=1)

    async def action() -> str:
        await asyncio.sleep(0.5)  # ends while the renewal sent at 1/3 s is still on its way
        return "charged"

    # Act
    task = asyncio.create_task(coordinator.coordinate("op", "key", 600, JsonResultAdapter(), action))
    await asyncio.sleep(0.55)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # Assert
    stored = await repository.get("op", "key")
    assert stored is not None
    assert (stored.status, stored.result) == ("completed", "charged")


@pytest.mark.asyncio
async def test__coordinator__timeout_while_the_result_is_saved__is_a_timeout_error_with_the_result_saved(
    fake_redis: AsyncRedisClient,
) -> None:
    # Arrange
    repository = _SlowSaveRepository(fake_redis)
    coordinator = AsyncIdempotencyCoordinator(repository, IdempotencyDomainService())

    # Act
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await coordinator.coordinate("op", "key", 600, JsonResultAdapter(), _finished_action)

    # Assert
    stored = await repository.get("op", "key")
    assert stored is not None
    assert stored.result == "charged"


@pytest.mark.asyncio
@pytest.mark.parametrize("in_flight", ["wait", "run"])
async def test__coordinator__cancelled_and_the_store_hangs__gives_up_in_time_and_leaves_no_task(
    fake_redis: AsyncRedisClient, in_flight: InFlightMode
) -> None:
    # Arrange
    metrics = MagicMock(spec=IdempotencyMetricsProtocol)
    coordinator = AsyncIdempotencyCoordinator(
        _HangingSaveRepository(fake_redis), IdempotencyDomainService(), metrics=metrics, in_flight=in_flight
    )
    loop = asyncio.get_running_loop()

    # Act
    with patch(f"{COORDINATOR_MODULE}.CANCELLED_SAVE_TIMEOUT_SECONDS", 0.2):
        task = asyncio.create_task(coordinator.coordinate("op", "key", 600, JsonResultAdapter(), _finished_action))
        await asyncio.sleep(0.05)
        task.cancel()
        cancelled_at = loop.time()
        with pytest.raises(asyncio.CancelledError):
            await task
        elapsed = loop.time() - cancelled_at

    # Assert
    assert 0.15 <= elapsed < 1
    assert _other_tasks() == set()
    metrics.record_error.assert_called_once_with("op", "storage_save_error")


@pytest.mark.asyncio
async def test__coordinator__cancelled_and_a_renewal_hangs__gives_up_in_time_and_leaves_no_task(
    fake_redis: AsyncRedisClient,
) -> None:
    # Arrange
    coordinator = AsyncIdempotencyCoordinator(
        _HangingSaveRepository(fake_redis), IdempotencyDomainService(), in_flight_lease_seconds=1
    )

    async def action() -> str:
        await asyncio.sleep(0.5)  # ends while the renewal sent at 1/3 s hangs
        return "charged"

    # Act
    with patch(f"{COORDINATOR_MODULE}.CANCELLED_SAVE_TIMEOUT_SECONDS", 0.2):
        task = asyncio.create_task(coordinator.coordinate("op", "key", 600, JsonResultAdapter(), action))
        await asyncio.sleep(0.55)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)

    # Assert
    assert _other_tasks() == set()
