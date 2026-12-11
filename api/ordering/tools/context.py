from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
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
    taste: list[str] = field(default_factory=list)
    dietetic_restrictions: list[str] = field(default_factory=list)
    usual_items: list[dict[str, Any]] = field(default_factory=list)
    favorite_store_ids: list[int] = field(default_factory=list)
