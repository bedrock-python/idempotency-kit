"""Unit tests for Redis repository."""

import importlib.util
import re
import sys
from datetime import UTC, datetime, timedelta
from importlib.metadata import metadata
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock, patch

import meteorjson as orjson
import pytest
from fakeredis import FakeAsyncRedis as AsyncRedisClient

from idempotency_kit import (
    AsyncIdempotencyCoordinator,
    IdempotencyDomainService,
    IdempotencyError,
    IdempotencyKeyCollisionError,
    IdempotencyRecord,
    IdempotencyStorageError,
    IdempotencyValidationError,
    JsonResultAdapter,
)
from idempotency_kit.core.constants import MAX_KEY_LENGTH, MAX_OPERATION_LENGTH
from idempotency_kit.core.protocols.metrics import IdempotencyMetricsProtocol
from idempotency_kit.infra.storage.redis.aio import RedisAsyncIdempotencyRepository


@pytest.mark.asyncio
async def test_redis_save_and_get(fake_redis: AsyncRedisClient) -> None:
    """Test saving and getting a record from Redis."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)
    service = IdempotencyDomainService()

    record = service.create_record(operation="test", idempotency_key="key", result={"foo": "bar"})

    await repo.save(record)

    retrieved = await repo.get("test", "key")
    assert retrieved is not None
    assert retrieved.result == {"foo": "bar"}
    assert retrieved.operation == "test"
    assert retrieved.idempotency_key == "key"


@pytest.mark.asyncio
async def test_redis_get_not_found(fake_redis: AsyncRedisClient) -> None:
    """Test getting a non-existent record."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)
    assert await repo.get("none", "none") is None


@pytest.mark.asyncio
async def test_redis_delete(fake_redis: AsyncRedisClient) -> None:
    """Test deleting a record."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)
    service = IdempotencyDomainService()

    record = service.create_record(operation="test", idempotency_key="key", result={})
    await repo.save(record)

    assert await repo.delete("test", "key") is True
    assert await repo.get("test", "key") is None
    assert await repo.delete("test", "key") is False


@pytest.mark.asyncio
async def test_redis_corrupted_data(fake_redis: AsyncRedisClient) -> None:
    """Test behavior when data in Redis is corrupted."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)

    # Set invalid JSON directly to Redis
    await fake_redis.set("idempotency:test:key", "invalid-json")

    with pytest.raises(IdempotencyError, match="Corrupted idempotency record"):
        await repo.get("test", "key")


@pytest.mark.asyncio
async def test_redis_validation_error_on_get(fake_redis: AsyncRedisClient) -> None:
    """Test behavior when data in Redis is valid JSON but fails Pydantic validation."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)

    # Set JSON with missing required fields
    await fake_redis.set("idempotency:test:key", '{"operation": "test"}')

    with pytest.raises(IdempotencyValidationError, match="Invalid record data"):
        await repo.get("test", "key")


@pytest.mark.asyncio
async def test_redis_save_expired_record(fake_redis: AsyncRedisClient) -> None:
    """Test that saving an already expired record raises an error."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)

    now = datetime.now(UTC)
    record = IdempotencyRecord(
        operation="test",
        idempotency_key="key",
        result={},
        created_at=now - timedelta(minutes=20),
        expires_at=now - timedelta(minutes=10),
    )

    with pytest.raises(IdempotencyValidationError, match="Cannot save already expired record"):
        await repo.save(record)
    assert await repo.get("test", "key") is None


@pytest.mark.asyncio
async def test_redis_save_collision(fake_redis: AsyncRedisClient) -> None:
    """Test that saving duplicate key raises IdempotencyKeyCollisionError."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)
    service = IdempotencyDomainService()

    record = service.create_record(operation="test", idempotency_key="key", result={})
    await repo.save(record)

    with pytest.raises(IdempotencyKeyCollisionError):
        await repo.save(record)


@pytest.mark.asyncio
async def test_redis_get_exception(fake_redis: AsyncRedisClient) -> None:
    """Test get() when Redis raises an exception."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)
    with (
        patch.object(fake_redis, "get", side_effect=Exception("Redis down")),
        pytest.raises(IdempotencyStorageError, match="Redis storage failure"),
    ):
        await repo.get("test", "key")


@pytest.mark.asyncio
async def test_redis_save_exception(fake_redis: AsyncRedisClient) -> None:
    """Test save() when Redis raises an exception."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)
    service = IdempotencyDomainService()
    record = service.create_record("test", "key", {})
    with (
        patch.object(fake_redis, "set", side_effect=Exception("Redis down")),
        pytest.raises(IdempotencyStorageError, match="Redis storage failure"),
    ):
        await repo.save(record)


@pytest.mark.asyncio
async def test_redis_delete_exception(fake_redis: AsyncRedisClient) -> None:
    """Test delete() when Redis raises an exception."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)
    with (
        patch.object(fake_redis, "delete", side_effect=Exception("Redis down")),
        pytest.raises(IdempotencyStorageError, match="Redis storage failure"),
    ):
        await repo.delete("test", "key")


@pytest.mark.asyncio
async def test_redis_get_many_exception(fake_redis: AsyncRedisClient) -> None:
    """Test get_many() when Redis raises an exception."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)
    with (
        patch.object(fake_redis, "mget", side_effect=Exception("Redis down")),
        pytest.raises(IdempotencyStorageError, match="Redis storage failure"),
    ):
        await repo.get_many("test", ["key"])


@pytest.mark.asyncio
async def test_redis_save_many_exception(fake_redis: AsyncRedisClient) -> None:
    """Test save_many() when Redis raises an exception."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)
    service = IdempotencyDomainService()
    record = service.create_record("test", "key", {})
    with (
        patch.object(fake_redis, "pipeline", side_effect=Exception("Redis down")),
        pytest.raises(IdempotencyStorageError, match="Bulk save failure"),
    ):
        await repo.save_many([record])


@pytest.mark.asyncio
async def test_redis_delete_many_exception(fake_redis: AsyncRedisClient) -> None:
    """Test delete_many() when Redis raises an exception."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)
    with (
        patch.object(fake_redis, "delete", side_effect=Exception("Redis down")),
        pytest.raises(IdempotencyStorageError, match="Redis storage failure"),
    ):
        await repo.delete_many("test", ["key"])


@pytest.mark.asyncio
async def test_redis_validate_inputs(fake_redis: AsyncRedisClient) -> None:
    """Test input validation in repository."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)

    with pytest.raises(IdempotencyValidationError, match="operation"):
        await repo.get("", "key")

    with pytest.raises(IdempotencyValidationError, match="idempotency_key"):
        await repo.get("op", " ")


@pytest.mark.asyncio
async def test_validate_inputs_max_length(fake_redis: AsyncRedisClient) -> None:
    """Test input validation for maximum lengths."""

    repo = RedisAsyncIdempotencyRepository(fake_redis)

    with pytest.raises(IdempotencyValidationError, match="at most 100 characters"):
        await repo.get("a" * (MAX_OPERATION_LENGTH + 1), "key")

    with pytest.raises(IdempotencyValidationError, match="at most 255 characters"):
        await repo.get("op", "a" * (MAX_KEY_LENGTH + 1))


@pytest.mark.asyncio
async def test_validate_inputs_colon(fake_redis: AsyncRedisClient) -> None:
    """Test input validation for colons."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)

    with pytest.raises(IdempotencyValidationError, match="cannot contain ':'"):
        await repo.get("op:with:colon", "key")

    with pytest.raises(IdempotencyValidationError, match="cannot contain ':'"):
        await repo.get("op", "key:with:colon")


@pytest.mark.asyncio
async def test_redis_get_expired_record(fake_redis: AsyncRedisClient) -> None:
    """Test get() with an expired record in Redis."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)

    now = datetime.now(UTC)
    record = IdempotencyRecord(
        operation="test",
        idempotency_key="key",
        result={},
        created_at=now - timedelta(minutes=20),
        expires_at=now - timedelta(minutes=10),
    )

    await fake_redis.set("idempotency:test:key", orjson.dumps(record.model_dump(mode="json")))

    # Should return None AND delete from Redis
    assert await repo.get("test", "key") is None
    assert await fake_redis.get("idempotency:test:key") is None


@pytest.mark.asyncio
async def test_redis_get_expired_record_delete_failure(fake_redis: AsyncRedisClient) -> None:
    """Test get() with an expired record when delete from Redis fails."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)

    now = datetime.now(UTC)
    record = IdempotencyRecord(
        operation="test",
        idempotency_key="key",
        result={},
        created_at=now - timedelta(minutes=20),
        expires_at=now - timedelta(minutes=10),
    )

    await fake_redis.set("idempotency:test:key", orjson.dumps(record.model_dump(mode="json")))

    with (
        patch.object(fake_redis, "delete", side_effect=Exception("Redis down")),
        patch("idempotency_kit.infra.storage.redis.aio.repository.logger.warning") as mock_log,
    ):
        # Should return None even if delete fails
        assert await repo.get("test", "key") is None
        mock_log.assert_called_with(
            "Failed to delete expired record from Redis",
            extra={"operation": "test", "key": "key"},
            exc_info=True,
        )


@pytest.mark.asyncio
async def test_repository_import_error() -> None:
    """Test that RedisAsyncIdempotencyRepository raises ImportError when redis package is missing."""
    import idempotency_kit.infra.storage.redis.aio.repository as repo_module  # noqa: PLC0415

    with (
        patch.object(repo_module, "_HAS_REDIS", False),
        pytest.raises(ImportError, match="requires redis"),
    ):
        RedisAsyncIdempotencyRepository(MagicMock())


@pytest.mark.asyncio
async def test_repository_import_error_names_the_declared_extra() -> None:
    """The install hint has to name an extra this distribution actually declares."""
    import idempotency_kit.infra.storage.redis.aio.repository as repo_module  # noqa: PLC0415

    with (
        patch.object(repo_module, "_HAS_ORJSON", False),
        pytest.raises(ImportError) as exc_info,
    ):
        RedisAsyncIdempotencyRepository(MagicMock())

    message = str(exc_info.value)
    named_extra = re.search(r"idempotency-kit\[([^\]]+)\]", message)
    assert named_extra is not None
    assert named_extra.group(1) in (metadata("idempotency-kit").get_all("Provides-Extra") or [])
    assert "redis-client-kit" not in message


def _fresh_module(monkeypatch: pytest.MonkeyPatch, **modules: ModuleType | None) -> ModuleType:
    """Run the module's imports again with ``modules`` in place; ``None`` makes an import fail."""
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    spec = importlib.util.find_spec("idempotency_kit.infra.storage.redis.aio.repository")
    assert spec is not None and spec.loader is not None
    fresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fresh)
    return fresh


def test_repository_module_uses_orjson_when_only_orjson_is_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """An orjson installed by hand, without the extra, keeps the repository working."""
    plain_orjson = ModuleType("orjson")

    module = _fresh_module(monkeypatch, meteorjson=None, orjson=plain_orjson)

    assert module._HAS_ORJSON is True
    assert module.orjson is plain_orjson


def test_repository_module_without_meteorjson_and_orjson_refuses_to_build(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _fresh_module(monkeypatch, meteorjson=None, orjson=None)

    with pytest.raises(ImportError, match="requires redis and meteorjson"):
        module.RedisAsyncIdempotencyRepository(MagicMock())


@pytest.mark.asyncio
async def test_storage_error_original_error_all_methods(fake_redis: AsyncRedisClient) -> None:
    """Test that IdempotencyStorageError contains the original exception for all methods."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)
    original_exc = Exception("Redis is down")
    service = IdempotencyDomainService()
    record = service.create_record("test", "key", {})

    # save
    with (
        patch.object(fake_redis, "set", side_effect=original_exc),
        pytest.raises(IdempotencyStorageError) as exc_info,
    ):
        await repo.save(record)
    assert exc_info.value.original_error is original_exc

    # delete
    with (
        patch.object(fake_redis, "delete", side_effect=original_exc),
        pytest.raises(IdempotencyStorageError) as exc_info,
    ):
        await repo.delete("test", "key")
    assert exc_info.value.original_error is original_exc

    # get_many
    with (
        patch.object(fake_redis, "mget", side_effect=original_exc),
        pytest.raises(IdempotencyStorageError) as exc_info,
    ):
        await repo.get_many("test", ["key"])
    assert exc_info.value.original_error is original_exc

    # delete_many
    with (
        patch.object(fake_redis, "delete", side_effect=original_exc),
        pytest.raises(IdempotencyStorageError) as exc_info,
    ):
        await repo.delete_many("test", ["key"])
    assert exc_info.value.original_error is original_exc


@pytest.mark.asyncio
async def test_redis_save_serialization_error(fake_redis: AsyncRedisClient) -> None:
    """Test save() with serialization error."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)
    service = IdempotencyDomainService()
    record = service.create_record("test", "key", {"foo": "bar"})

    with (
        patch("meteorjson.dumps", side_effect=Exception("orjson error")),
        pytest.raises(IdempotencyError, match="Serialization failed"),
    ):
        await repo.save(record)


@pytest.mark.asyncio
async def test_redis_get_many_mixed(fake_redis: AsyncRedisClient) -> None:
    """Test get_many with valid, expired and corrupted records."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)

    now = datetime.now(UTC)
    valid_record = IdempotencyRecord(
        operation="test",
        idempotency_key="valid",
        result={"v": 1},
        created_at=now,
        expires_at=now + timedelta(minutes=10),
    )
    expired_record = IdempotencyRecord(
        operation="test",
        idempotency_key="expired",
        result={"e": 1},
        created_at=now - timedelta(minutes=20),
        expires_at=now - timedelta(minutes=10),
    )

    await fake_redis.set("idempotency:test:valid", orjson.dumps(valid_record.model_dump(mode="json")))
    await fake_redis.set("idempotency:test:expired", orjson.dumps(expired_record.model_dump(mode="json")))
    await fake_redis.set("idempotency:test:corrupted", b"invalid-json")

    with pytest.raises(IdempotencyError, match="Corrupted idempotency record"):
        await repo.get_many("test", ["valid", "expired", "corrupted", "missing"])


@pytest.mark.asyncio
async def test_redis_save_many_serialization_error(fake_redis: AsyncRedisClient) -> None:
    """Test save_many with serialization error for some records."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)
    service = IdempotencyDomainService()
    record1 = service.create_record("test", "key1", {"v": 1})
    record2 = service.create_record("test", "key2", {"v": 2})

    valid_data = orjson.dumps(record1.model_dump(mode="json"))

    with (
        patch("meteorjson.dumps", side_effect=[valid_data, Exception("orjson error")]),
        pytest.raises(IdempotencyError, match="Bulk save completed with issues"),
    ):
        await repo.save_many([record1, record2])

    assert await repo.get("test", "key1") is not None
    assert await repo.get("test", "key2") is None


@pytest.mark.asyncio
async def test_redis_error_on_redis_down() -> None:
    """Test behavior when Redis is down."""

    # Create a mock client that raises an exception
    mock_redis = AsyncMock(spec=AsyncRedisClient)
    mock_redis.get.side_effect = Exception("Connection refused")
    mock_redis.set.side_effect = Exception("Connection refused")

    repo = RedisAsyncIdempotencyRepository(mock_redis)
    service = IdempotencyDomainService()
    record = service.create_record("test", "key", {})

    # get should raise IdempotencyStorageError
    with pytest.raises(IdempotencyStorageError, match="Redis storage failure") as exc_info:
        await repo.get("test", "key")
    assert exc_info.value.operation == "test"
    assert exc_info.value.original_error is not None

    # save should raise IdempotencyStorageError
    with pytest.raises(IdempotencyStorageError, match="Redis storage failure") as exc_info:
        await repo.save(record)
    assert exc_info.value.operation == "test"
    assert exc_info.value.original_error is not None


@pytest.mark.asyncio
async def test_metrics_comprehensive(fake_redis: AsyncRedisClient) -> None:
    """Test all metrics methods are called correctly."""
    metrics_mock = MagicMock(spec=IdempotencyMetricsProtocol)
    repo = RedisAsyncIdempotencyRepository(fake_redis, metrics=metrics_mock)
    service = IdempotencyDomainService()

    # Hit, miss, collision and the latency of get and save belong to the coordinator,
    # so that a collector shared by both layers counts each operation once.
    record = service.create_record("op", "hit", {"r": 1})
    await repo.save(record)
    await repo.get("op", "hit")
    await repo.get("op", "miss")
    with pytest.raises(IdempotencyKeyCollisionError):
        await repo.save(record)
    metrics_mock.record_hit.assert_not_called()
    metrics_mock.record_miss.assert_not_called()
    metrics_mock.record_collision.assert_not_called()
    metrics_mock.record_latency.assert_not_called()

    # record_error on serialization failure
    with (
        patch("meteorjson.dumps", side_effect=Exception("err")),
        pytest.raises(IdempotencyError),
    ):
        await repo.save(service.create_record("op", "err", {}))
    metrics_mock.record_error.assert_called_with("op", "serialization_error")

    # record_error on Redis failure
    with (
        patch.object(fake_redis, "get", side_effect=Exception("RedisError")),
        pytest.raises(IdempotencyStorageError),
    ):
        await repo.get("op", "redis_err")
    metrics_mock.record_error.assert_called_with("op", "Exception")

    # record_bulk_hit and record_bulk_miss on get_many
    # First, save a record under "bulk" operation to get a hit
    await repo.save(service.create_record("bulk", "hit", {"r": 1}))
    metrics_mock.record_bulk_hit.reset_mock()
    metrics_mock.record_bulk_miss.reset_mock()

    await repo.get_many("bulk", ["hit", "miss", "miss2"])
    metrics_mock.record_bulk_hit.assert_called_with("bulk", 1)
    metrics_mock.record_bulk_miss.assert_called_with("bulk", 2)

    # delete and get_many have no coordinator equivalent, so the repository times them
    await repo.delete("op", "hit")
    assert [call.args[1] for call in metrics_mock.record_latency.call_args_list] == ["get_many", "delete"]


@pytest.mark.asyncio
async def test_metrics_shared_with_coordinator_count_each_operation_once(fake_redis: AsyncRedisClient) -> None:
    """One collector wired to both layers -- what the shipped providers do -- must not count twice."""
    metrics_mock = MagicMock(spec=IdempotencyMetricsProtocol)
    repo = RedisAsyncIdempotencyRepository(fake_redis, key_prefix="shared:", metrics=metrics_mock)
    coordinator = AsyncIdempotencyCoordinator(
        repository=repo,
        domain_service=IdempotencyDomainService(),
        metrics=metrics_mock,
    )
    adapter: JsonResultAdapter = JsonResultAdapter()

    async def action() -> dict[str, int]:
        return {"r": 1}

    # Act
    await coordinator.coordinate("op.shared", "key", 600, adapter, action)
    await coordinator.coordinate("op.shared", "key", 600, adapter, action)

    # Assert
    assert metrics_mock.record_miss.call_count == 1
    assert metrics_mock.record_hit.call_count == 1
    assert metrics_mock.record_collision.call_count == 0
    assert [call.args[1] for call in metrics_mock.record_latency.call_args_list] == [
        "reserve",
        "save",
        "reserve",
        "get",
    ]


@pytest.mark.asyncio
async def test_redis_save_subsecond_ttl(fake_redis: AsyncRedisClient) -> None:
    """Test that sub-second TTL is rounded up to 1 second."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)

    now = datetime.now(UTC)
    # TTL is 0.1s
    record = IdempotencyRecord(
        operation="test",
        idempotency_key="subsecond",
        result={},
        created_at=now,
        expires_at=now + timedelta(milliseconds=100),
    )

    # Mock set to verify ex argument
    with patch.object(fake_redis, "set", wraps=fake_redis.set) as mock_set:
        await repo.save(record)
        # Should be called with ex=1
        mock_set.assert_called_once()
        _, kwargs = mock_set.call_args
        assert kwargs["ex"] == 1
    custom_prefix = "custom:prefix:"
    repo = RedisAsyncIdempotencyRepository(fake_redis, key_prefix=custom_prefix)
    service = IdempotencyDomainService()

    record = service.create_record(operation="test", idempotency_key="key", result={"foo": "bar"})
    await repo.save(record)

    # Assert Redis key starts with custom_prefix
    keys = await fake_redis.keys("*")  # type: ignore[attr-defined]
    # fake-redis might return bytes
    key_found = any(k.decode() == f"{custom_prefix}test:key" for k in keys)
    assert key_found is True


@pytest.mark.asyncio
async def test_redis_replace_overwrites_the_pending_record(fake_redis: AsyncRedisClient) -> None:
    """replace() is save() without NX: it is how a reservation becomes a result."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)
    service = IdempotencyDomainService()
    await repo.save(service.create_pending_record("test", "key", lease_seconds=30))

    await repo.replace(service.create_record("test", "key", {"foo": "bar"}, ttl_minutes=10))

    stored = await repo.get("test", "key")
    assert stored is not None
    assert stored.status == "completed"
    assert stored.result == {"foo": "bar"}
    assert 500 < await fake_redis.ttl("idempotency:test:key") <= 600  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_redis_replace_writes_when_the_key_is_free(fake_redis: AsyncRedisClient) -> None:
    """A reservation whose lease ran out leaves nothing behind; the result is still written."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)
    service = IdempotencyDomainService()

    await repo.replace(service.create_record("test", "key", {"foo": "bar"}))

    stored = await repo.get("test", "key")
    assert stored is not None
    assert stored.result == {"foo": "bar"}


@pytest.mark.asyncio
async def test_redis_replace_exception(fake_redis: AsyncRedisClient) -> None:
    """Test replace() when Redis raises an exception."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)
    service = IdempotencyDomainService()
    record = service.create_record("test", "key", {})
    original_exc = Exception("Redis down")
    with (
        patch.object(fake_redis, "set", side_effect=original_exc),
        pytest.raises(IdempotencyStorageError, match="Redis storage failure during replace") as exc_info,
    ):
        await repo.replace(record)
    assert exc_info.value.original_error is original_exc


@pytest.mark.asyncio
async def test_redis_replace_expired_record(fake_redis: AsyncRedisClient) -> None:
    """Test that replacing with an already expired record raises an error."""
    repo = RedisAsyncIdempotencyRepository(fake_redis)

    now = datetime.now(UTC)
    record = IdempotencyRecord(
        operation="test",
        idempotency_key="key",
        result={},
        created_at=now - timedelta(minutes=20),
        expires_at=now - timedelta(minutes=10),
    )

    with pytest.raises(IdempotencyValidationError, match="Cannot save already expired record"):
        await repo.replace(record)
