from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from .catalog_refs import CatalogRefs


@dataclass
class ToolResult:
    summary: str
    data: dict[str, Any]


@dataclass
class ToolContext:
    gateway: Any
    user_id: Any
    address_id: Any
    lat: float
    lng: float
    store_type: str
    catalog_refs: CatalogRefs
    allergies: list[str]
    budget: int | None
    confirmation: Any
    align_picks: Callable[..., Awaitable[list[dict[str, Any]]]]
    map_mood: Callable[..., Awaitable[list[str]]]
