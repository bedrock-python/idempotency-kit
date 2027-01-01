# idempotency-kit

Idempotency keys for async Python: one execution per key, and the stored result for every retry.

[![PyPI](https://img.shields.io/pypi/v/idempotency-kit?color=blue)](https://pypi.org/project/idempotency-kit/)
[![Python](https://img.shields.io/pypi/pyversions/idempotency-kit)](https://pypi.org/project/idempotency-kit/)
[![License](https://img.shields.io/github/license/bedrock-python/idempotency-kit)](LICENSE)
[![CI](https://github.com/bedrock-python/idempotency-kit/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/bedrock-python/idempotency-kit/actions/workflows/ci.yml)
[![codecov](https://codecov.io/gh/bedrock-python/idempotency-kit/graph/badge.svg)](https://codecov.io/gh/bedrock-python/idempotency-kit)
[![Docs](https://img.shields.io/badge/docs-online-blue)](https://bedrock-python.github.io/idempotency-kit/)

Wrap a use case, a job or a message handler, and a repeated call with the same key gets the stored result instead of running again. A retry that arrives while the first call is still running waits for it, or gets a 409. Results live in Redis. It is a result cache with an in-flight reservation, not a distributed transaction: see [what it guarantees](https://bedrock-python.github.io/idempotency-kit/architecture/).

> [!TIP]
> **Building this with an AI assistant?** Hand it
> **[one page](https://bedrock-python.github.io/idempotency-kit/agents/)** instead of the
> whole site: the complete API surface, the rules that break code when they are broken —
> what the key actually identifies, what two concurrent callers really do, how a TTL in
> seconds is rounded — the mistakes models make with this API, and a map of which page to
> fetch for the rest. Every docs page is also served as raw Markdown at its own URL, and a
> **Copy page** button at the top of each one hands it straight to a chat window.

## Features

- **Clean Architecture**: core domain separated from infrastructure
- **Protocol-Based**: easy to swap storage backends (Redis, custom)
- **Type-Safe**: full type hints with Pydantic validation
- **Async First**: built for asyncio applications
- **Fails open or closed**: by default a Redis outage runs the action unreserved; `on_storage_error="raise"` refuses instead
- **Transactional on PostgreSQL**: the record can be committed together with your own rows, or not at all
- **In-flight Reservation**: a retry that arrives while the original is still running waits for its result or gets a 409; the action runs once
- **Request Fingerprints**: name the parameters that identify a request, and a key reused for a different one is refused instead of replayed
- **Observability**: built-in metrics (hits, misses, collisions, latency)
- **Bulk Operations**: efficient `get_many`, `save_many`, `delete_many`
- **Redis Cluster Compatible**: non-transactional pipelines
- **Decorator Pattern**: `@async_idempotent` for zero-boilerplate integration

## When to use it, and when not

idempotency-kit fits an async Python 3.11+ service with Redis that wants idempotency at the use-case level, so the same guard covers an HTTP handler, a background job and a message consumer: retries that arrive while the first call is still running collapse into one execution, and a key reused for a different request is refused instead of replayed.

Something else is probably the better fit when:

- **You only need `Idempotency-Key` on a few HTTP endpoints.** A middleware that caches the response by header is less to wire. There are several for ASGI frameworks, and [django-idempotency-key](https://github.com/yoyowallet/django-idempotency-key) for Django.
- **The write already has a natural key.** If the effect can be an `INSERT ... ON CONFLICT DO NOTHING` on a unique constraint, the database is your idempotency layer and a second store adds nothing.
- **A repeat is unacceptable even when Redis is down.** The reservation is a lease, and by default a store outage runs the action unreserved. For a charge or an email that nothing downstream deduplicates, set `on_storage_error="raise"`, or, when the effect is a write to PostgreSQL, keep the record [in the same transaction](https://bedrock-python.github.io/idempotency-kit/postgres/).
- **Your code is synchronous, or your store is neither Redis nor PostgreSQL.** There is no sync API, and another store means implementing the repository protocol.

## Installation

```bash
pip install idempotency-kit

# With Redis support (recommended)
pip install idempotency-kit[redis]

# With the record in your own PostgreSQL transaction
pip install idempotency-kit[postgres]

# With Dishka DI
pip install idempotency-kit[dishka,redis]
```

**Requirements:** Python 3.11+, and Redis 6+ or PostgreSQL with SQLAlchemy 2

## Quick start

```python
from idempotency_kit import AsyncIdempotencyCoordinator, PydanticResultAdapter, async_idempotent

class CreateOrderUseCase:
    def __init__(self, uow: AsyncUnitOfWork, coordinator: AsyncIdempotencyCoordinator):
        self._uow = uow
        self.coordinator = coordinator

    @async_idempotent(
        operation="order.create",
        adapter=PydanticResultAdapter(OrderDTO),
    )
    async def execute(
        self,
        dto: CreateOrderDTO,
        idempotency_key: str | None = None,
    ) -> OrderDTO:
        """Create order - idempotency handled automatically."""
        async with self._uow.transaction() as tx:
            # Business logic only; the decorator handles the key
            order = await tx.orders.create(dto.items, dto.total)
            await tx.outbox.create(OrderCreatedEvent(order_id=order.id))
            
            return OrderDTO.from_entity(order)
```

Pass `idempotency_key` to downstream services for distributed idempotency:

```python
# Orchestrate multiple services with same key
await identity_service.create_user(..., idempotency_key=idempotency_key)
await payment_service.charge(..., idempotency_key=idempotency_key)
```

## How it works

### 1. Client provides key

```
POST /api/orders
Idempotency-Key: abc-123-def
```

### 2. Server checks cache

```python
cached = await repo.get("order.create", "abc-123-def")
if cached:
    return cached.result  # Return immediately
```

### 3. Server executes (if not cached)

```python
order = await create_order(dto)
await repo.save(record)  # Cache result for future requests
return order
```

### 4. Concurrent requests handled

If two requests arrive while the first is still executing:

- First request: reserves the key, executes, writes the result over the reservation
- Second request: finds the reservation, waits for the first result and returns it (or gets a 409 with `in_flight="raise"`)

Both requests get the **same result**, and the business logic ran once.

## Use cases

- **HTTP APIs**: ensure POST/PUT requests are idempotent
- **Background Jobs**: prevent duplicate processing on retries
- **Event consumers and queues**: a redelivered message gets the stored result instead of a second run

## Documentation

**[Full documentation](https://bedrock-python.github.io/idempotency-kit/)**

- [For AI agents](https://bedrock-python.github.io/idempotency-kit/agents/) — the whole library on one page
- [Quick Start](https://bedrock-python.github.io/idempotency-kit/quickstart/) — get started in 5 minutes
- [User Guide](https://bedrock-python.github.io/idempotency-kit/user_guide/) — detailed usage and patterns
- [In your PostgreSQL transaction](https://bedrock-python.github.io/idempotency-kit/postgres/) — the record and your rows in one commit
- [Architecture](https://bedrock-python.github.io/idempotency-kit/architecture/) — design principles
- [API Reference](https://bedrock-python.github.io/idempotency-kit/api_reference/) — complete API docs

## Development

```bash
make install          # uv sync --group dev
make check            # ruff + mypy
make test-unit        # unit tests (no Docker)
make test-integration # integration tests (Docker required)
make test             # all tests with coverage
make docs-serve       # local docs preview
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for the full guide.

## License

[Apache 2.0](LICENSE)
