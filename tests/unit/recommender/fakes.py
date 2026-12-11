from __future__ import annotations

import asyncio
import copy
import uuid
from collections import defaultdict, deque
from collections.abc import Callable, Sequence
from types import SimpleNamespace
from typing import Any

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from api.ordering.mcp_gateway import McpGateway
from api.ordering.tools import CatalogRefs, ToolContext

STORE_TYPE = "restaurant"
HOME_ADDRESS_ID = 5551
HOME_LAT = 4.6712
HOME_LNG = -74.0551
PICANTE_STORE_ID = 900001
SUSHI_STORE_ID = 900002
VEGGIE_STORE_ID = 900003


def product_fixture(
    product_id: str,
    name: str,
    price: int,
    description: str = "",
    *,
    in_stock: bool = True,
    has_toppings: bool = False,
) -> dict[str, Any]:
    return {
        "id": product_id,
        "name": name,
        "description": description,
        "price": price,
        "has_toppings": has_toppings,
        "in_stock": in_stock,
        "image": f"https://images.rappi.com/products/{product_id}.png",
    }


def store_fixture(
    store_id: int,
    store_name: str,
    products: list[dict[str, Any]],
    *,
    rating: float = 4.5,
    total_reviews: int = 200,
    delivery_now: bool = True,
) -> dict[str, Any]:
    return {
        "store_id": store_id,
        "store_name": store_name,
        "store_type": STORE_TYPE,
        "eta": "25-35 min",
        "delivery_now": delivery_now,
        "store_rating_score": rating,
        "total_reviews": total_reviews,
        "products": products,
    }


def default_responses() -> dict[str, Any]:
    return {
        "whoami": {
            "status": "success",
            "data": {
                "rappi_user_id": 112233,
                "active_address": {
                    "id": HOME_ADDRESS_ID,
                    "address": "Calle 1 # 2-3",
                    "lat": HOME_LAT,
                    "lng": HOME_LNG,
                },
            },
        },
        "get_user_addresses": {
            "status": "success",
            "addresses": [
                {
                    "id": HOME_ADDRESS_ID,
                    "tag": "Casa",
                    "lat": HOME_LAT,
                    "lng": HOME_LNG,
                    "active": True,
                }
            ],
        },
        "get_user_preferences": {
            "status": "success",
            "data": {
                "allergies": ["maní"],
                "dietetic_restrictions": ["sin cerdo"],
                "taste": ["picante"],
            },
        },
        "get_user_payment_methods": {
            "status": "success",
            "payment_methods": [{"id": "pm-1", "type": "credit_card", "is_default": True}],
        },
        "get_order_history": {
            "status": "success",
            "data": {
                "orders": [
                    {
                        "order_id": 201,
                        "created_at": "2025-01-01T12:00:00Z",
                        "store": {"store_id": PICANTE_STORE_ID, "name": "Picante House"},
                        "products": [
                            {
                                "id": "p-1001",
                                "store_id": PICANTE_STORE_ID,
                                "name": "Alitas picantes x8",
                                "units": 1,
                            }
                        ],
                    },
                    {
                        "order_id": 200,
                        "created_at": "2024-12-20T12:00:00Z",
                        "store": {"store_id": PICANTE_STORE_ID, "name": "Picante House"},
                        "products": [
                            {
                                "id": "p-1001",
                                "store_id": PICANTE_STORE_ID,
                                "name": "Alitas picantes x8",
                                "units": 1,
                            }
                        ],
                    },
                ]
            },
        },
        "get_stores_categories": {
            "status": "success",
            "categories": [
                {"id": 1, "name": "Mexicana"},
                {"id": 2, "name": "Alitas"},
                {"id": 3, "name": "Sushi"},
            ],
        },
        "search_stores_products_available": {
            "status": "success",
            "match": True,
            "stores": [
                store_fixture(
                    PICANTE_STORE_ID,
                    "Picante House",
                    [
                        product_fixture("p-1001", "Alitas picantes x8", 28000, "BBQ picante"),
                        product_fixture("p-1002", "Pad thai", 31000, "Fideos con maní"),
                    ],
                    rating=4.7,
                    total_reviews=950,
                ),
                store_fixture(
                    SUSHI_STORE_ID,
                    "Sushi Fuego",
                    [
                        product_fixture("p-2001", "Combo sushi x12", 42000, "Para compartir"),
                        product_fixture("p-2002", "Roll salmón", 34000, "Salmón fresco"),
                    ],
                    rating=4.5,
                    total_reviews=300,
                ),
            ],
        },
        "get_restaurant_store_products": {
            "status": "success",
            "products": [
                product_fixture("p-1001", "Alitas picantes x8", 29500, "BBQ picante"),
                product_fixture("p-1003", "Tacos al pastor", 26000, "Tres tacos con piña"),
            ],
        },
        "get_restaurant_product_details": {
            "status": "success",
            "product": {"id": "p-1001", "name": "Alitas picantes x8", "price": 29500},
        },
        "create_shopping_cart": {"status": "success"},
        "view_cart": {
            "status": "success",
            "cart_data": {
                "store_id": PICANTE_STORE_ID,
                "store_name": "Picante House",
                "store_type": STORE_TYPE,
                "delivery_fee": 5000,
                "total": 34500,
                "products_summary": [
                    {
                        "product_id": "p-1001",
                        "name": "Alitas picantes x8",
                        "units": 1,
                        "price": 29500,
                    }
                ],
            },
        },
        "add_user_preference": {"status": "success"},
        "place_order": {"status": "success", "order_id": 99001},
        "get_order_status": {"status": "success", "order_status": "on_the_way"},
    }


class IsolatedMcpTransport:
    """In-memory MCP transport with per-tool queues, delays, and call recording."""

    def __init__(self, overrides: dict[str, Any] | None = None) -> None:
        self.responses = copy.deepcopy({**default_responses(), **(overrides or {})})
        self.queued: dict[str, deque[Any]] = defaultdict(deque)
        self.delays: dict[str, float] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def queue(self, tool_name: str, items: Sequence[Any]) -> None:
        self.queued[tool_name].extend(items)

    def set_delay(self, tool_name: str, seconds: float) -> None:
        self.delays[tool_name] = seconds

    def calls_to(self, tool_name: str) -> list[dict[str, Any]]:
        return [args for name, args in self.calls if name == tool_name]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((name, copy.deepcopy(arguments)))
        if name in self.delays:
            await asyncio.sleep(self.delays[name])
        if self.queued[name]:
            item = self.queued[name].popleft()
        else:
            item = self.responses.get(name)
        if item is None:
            raise AssertionError(f"No response configured for {name}")
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, Callable):
            return item(arguments)
        return copy.deepcopy(item)


class ScriptedToolChatModel(GenericFakeChatModel):
    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedToolChatModel:
        return self


class FakeIntents:
    async def get_live_intent(self, user_id: Any) -> None:
        return None

    async def cancel(self, intent_id: Any) -> None:
        return None


class FakeConfirmation:
    def __init__(self) -> None:
        self.proposals: list[dict[str, Any]] = []

    async def propose(self, **kwargs: Any) -> Any:
        self.proposals.append(kwargs)
        return SimpleNamespace(
            outcome="PENDING",
            link=None,
            intent_id=uuid.uuid4(),
            total=34500,
            store_name="Picante House",
            lines=[{"name": "Alitas picantes x8", "units": 1, "price": 29500}],
            delivery_fee=5000,
            currency="COP",
        )


def make_tool_context(
    transport: IsolatedMcpTransport,
    *,
    writes_enabled: bool = True,
    read_timeout_s: float = 3.0,
    **overrides: Any,
) -> ToolContext:
    async def align_picks(candidates: list, mood: str | None, budget: int | None) -> list[dict]:
        return [{"ref": c.ref, "reason": "buena opción"} for c in candidates[:1]]

    async def map_mood(mood: str, names: list[str]) -> list[str]:
        return [name for name in names if name.lower() in mood.lower()] or names[:1]

    values: dict[str, Any] = {
        "gateway": McpGateway(
            transport=transport,
            writes_enabled=writes_enabled,
            read_timeout_s=read_timeout_s,
        ),
        "user_id": uuid.uuid4(),
        "address_id": HOME_ADDRESS_ID,
        "lat": HOME_LAT,
        "lng": HOME_LNG,
        "store_type": STORE_TYPE,
        "catalog_refs": CatalogRefs(),
        "allergies": [],
        "budget": None,
        "confirmation": FakeConfirmation(),
        "align_picks": align_picks,
        "map_mood": map_mood,
    }
    values.update(overrides)
    return ToolContext(**values)


def tool_call(name: str, args: dict[str, Any], call_id: str) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])
