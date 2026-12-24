"""The request fingerprint: what makes two calls under one key the same request."""

import dataclasses
import hashlib
import json
from collections.abc import Iterable, Iterator, Mapping
from typing import Any

from pydantic import BaseModel, RootModel
from pydantic.fields import FieldInfo
from pydantic_core import to_jsonable_python


def fingerprint_of(**values: Any) -> str:
    """Hash the named values into the fingerprint of a request.

    Pydantic models, dataclasses, UUIDs, datetimes, Decimals and the JSON types are turned
    into JSON-able Python first, keys and the members of sets are sorted, and the SHA-256
    hex digest is returned, so two equal payloads built in different orders agree. This is
    what ``async_idempotent`` computes from ``fingerprint_params``; a caller of
    ``coordinate()`` uses it directly.

    Raises:
        pydantic_core.PydanticSerializationError: a value has no JSON form
    """
    canonical = _canonical_json(_sort_sets(values, to_jsonable_python(values)))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sort_sets(value: Any, dumped: Any) -> Any:
    """Sort the lists in ``dumped``, the JSON form of ``value``, that were sets in ``value``.

    A set of strings iterates in an order that differs between processes, so without this the
    same request fingerprinted by two workers is a key reuse. Where a custom serializer gave
    ``dumped`` another shape than ``value`` has, ``dumped`` stays as it is.
    """
    if isinstance(value, RootModel):
        return _sort_sets(value.root, dumped)
    if isinstance(dumped, dict):
        members = {key: _sort_sets(item, dumped[key]) for key, item in _members(value) if key in dumped}
        return {**dumped, **members}
    if isinstance(dumped, list) and isinstance(value, list | tuple | set | frozenset) and len(value) == len(dumped):
        items = [_sort_sets(item, dumped_item) for item, dumped_item in zip(value, dumped, strict=True)]
        return sorted(items, key=_canonical_json) if isinstance(value, set | frozenset) else items
    return dumped


def _members(value: Any) -> Iterator[tuple[Any, Any]]:
    """The items of a mapping, model or dataclass, under the keys they have in its JSON form."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            # A UUID or an enum key is a string in JSON; pydantic knows which one.
            yield key if type(key) is str else next(iter(to_jsonable_python({key: None}))), item
    elif isinstance(value, BaseModel):
        yield from _by_alias(type(value).model_fields, value)
    elif dataclasses.is_dataclass(value):
        names = [field.name for field in dataclasses.fields(value) if hasattr(value, field.name)]
        # Only a pydantic dataclass has these, and with them aliases.
        aliased = getattr(type(value), "__pydantic_fields__", {})
        yield from _by_alias(aliased, ((name, getattr(value, name)) for name in names))


def _by_alias(fields: Mapping[str, FieldInfo], items: Iterable[tuple[str, Any]]) -> Iterator[tuple[str, Any]]:
    for name, item in items:
        alias = fields[name].serialization_alias if name in fields else None
        yield alias or name, item
