import asyncio
import copy
from collections import defaultdict, deque
from collections.abc import Callable, Sequence
from typing import Any

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

# --- CONSTANTS ----------------------------------------------------------------
# Fixture shapes follow docs/reference/rappi-mcp-guide.md, never the real server.
# Shapes the guide marks as unverified (link tools, place_order, cart writes) are assumptions.

FAKE_ACCESS_TOKEN = "rappi-access-token-SECRET-123"
FAKE_REFRESH_TOKEN = "rappi-refresh-token-SECRET-456"
FAKE_RAPPI_USER_ID = 987654321
FAKE_WA_ID = "573001112233"
STORE_TYPE = "restaurant"
CURRENCY = "COP"

HOME_ADDRESS_ID = 5551
OFFICE_ADDRESS_ID = 5552
HOME_ADDRESS = {
    "id": HOME_ADDRESS_ID,
    "tag": "Casa",
    "address": "Calle 1 # 2-3",
    "lat": 4.6712,
    "lng": -74.0551,
    "active": True,
}
OFFICE_ADDRESS = {
    "id": OFFICE_ADDRESS_ID,
    "tag": "Oficina",
    "address": "Carrera 7 # 8-9",
    "lat": 4.6097,
    "lng": -74.0817,
    "active": False,
}

WHOAMI_RESPONSE = {
    "status": "success",
    "message": "ok",
    "data": {
        "rappi_user_id": FAKE_RAPPI_USER_ID,
        "country": "CO",
        "active_address": {
            "id": HOME_ADDRESS_ID,
            "address": HOME_ADDRESS["address"],
            "lat": HOME_ADDRESS["lat"],
            "lng": HOME_ADDRESS["lng"],
        },
    },
}

ADDRESSES_RESPONSE = {
    "status": "success",
    "message": "ok",
    "active_address": HOME_ADDRESS,
    "addresses": [HOME_ADDRESS, OFFICE_ADDRESS],
}

NO_ADDRESSES_RESPONSE = {
    "status": "success",
    "message": "ok",
    "active_address": None,
    "addresses": [],
}

PREFERENCES_EMPTY = {"status": "success", "message": "ok", "data": {}, "hint": "ask the user"}
PREFERENCES_PEANUT_ALLERGY = {
    "status": "success",
    "message": "ok",
    "data": {"allergies": ["maní"], "taste": ["spicy"]},
}

PICANTE_STORE_ID = 900001
SUSHI_STORE_ID = 900002
BURGER_STORE_ID = 900003
CLOSED_STORE_ID = 900004


# --- HELPERS ------------------------------------------------------------------


# One product the way search and menus return it; price is an integer in local currency.
def build_product(
    product_id: str,
    name: str,
    price: int,
    description: str = "",
    in_stock: bool = True,
    has_toppings: bool = False,
) -> dict[str, Any]:
    return {
        "id": product_id,
        "name": name,
        "description": description,
        "price": price,
        "price_money": {"amount": price, "currency": CURRENCY, "formatted": format_cop(price)},
        "has_toppings": has_toppings,
        "in_stock": in_stock,
        "image": f"https://images.rappi.com/products/{product_id}.png",
    }


# Colombian peso formatting used by the fixtures, e.g. 45900 -> "$45.900".
def format_cop(amount: int) -> str:
    return "$" + f"{amount:,}".replace(",", ".")


# One store in a search result, with its matching products.
def build_store(
    store_id: int,
    store_name: str,
    products: list[dict[str, Any]],
    rating: float | None,
    total_reviews: int,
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


# A view_cart answer with the given total; products_summary lines use product_id like the guide.
def build_view_cart(
    total: int,
    store_id: int = PICANTE_STORE_ID,
    lines: Sequence[tuple[str, str, int, int]] = (("p-1001", "Alitas picantes x8", 1, 28000),),
    delivery_fee: int = 5000,
) -> dict[str, Any]:
    products_summary = [
        {"product_id": product_id, "name": name, "units": units, "price": price}
        for product_id, name, units, price in lines
    ]
    return {
        "status": "success",
        "message": "ok",
        "cart_data": {
            "store_id": store_id,
            "store_name": "Picante House",
            "store_type": STORE_TYPE,
            "subtotal": total - delivery_fee,
            "delivery_fee": delivery_fee,
            "total": total,
            "total_money": {"amount": total, "currency": CURRENCY, "formatted": format_cop(total)},
            "products_summary": products_summary,
        },
    }


# The wrapper link tools are assumed to use; the guide marks their real answer as unverified.
def build_link_response(url: str) -> dict[str, Any]:
    return {"status": "success", "message": "ok", "data": {"url": url}}


# --- FIXTURE DATA -------------------------------------------------------------

SEARCH_RESPONSE = {
    "status": "success",
    "message": "ok",
    "match": True,
    "unmatched_terms": [],
    "stores": [
        build_store(
            PICANTE_STORE_ID,
            "Picante House",
            [
                build_product("p-1001", "Alitas picantes x8", 28000, "Alitas BBQ bien picantes"),
                build_product("p-1002", "Pad thai picante", 32000, "Fideos con salsa de maní"),
                build_product("p-1003", "Tacos al pastor", 26000, "Tres tacos con piña"),
            ],
            rating=4.7,
            total_reviews=1798,
        ),
        build_store(
            SUSHI_STORE_ID,
            "Sushi Fuego",
            [
                build_product("p-2001", "Roll spicy tuna", 35000, "Atún con sriracha"),
                build_product("p-2002", "Roll acevichado", 39000, "Salmón y salsa acevichada"),
            ],
            rating=4.4,
            total_reviews=320,
        ),
        build_store(
            BURGER_STORE_ID,
            "Burger Diablo",
            [
                build_product("p-3001", "Burger jalapeño", 31000, "Carne, queso y jalapeños"),
                build_product("p-3002", "Burger doble XL", 58000, "Doble carne para compartir"),
                build_product("p-3003", "Papas cajún", 12000, "Papas con especias", in_stock=False),
            ],
            rating=4.9,
            total_reviews=12,
        ),
        build_store(
            CLOSED_STORE_ID,
            "Wok Cerrado",
            [build_product("p-4001", "Arroz chaufa picante", 27000, "Arroz salteado")],
            rating=4.8,
            total_reviews=900,
            delivery_now=False,
        ),
    ],
}

STORE_MENU_RESPONSE = {
    "status": "success",
    "message": "ok",
    "store_id": str(PICANTE_STORE_ID),
    "products": [
        build_product("p-1001", "Alitas picantes x8", 28000, "Alitas BBQ bien picantes"),
        build_product("p-1003", "Tacos al pastor", 26000, "Tres tacos con piña"),
        build_product("p-1004", "Limonada", 8000, "Limonada natural", has_toppings=True),
    ],
}

PRODUCT_DETAILS_RESPONSE = {
    "status": "success",
    "message": "ok",
    "product": {
        "id": "p-1004",
        "name": "Limonada",
        "price": 8000,
        "toppings": [
            {
                "topping_category_id": "tc-1",
                "name": "Tamaño",
                "min": 1,
                "max": 1,
                "options": [
                    {"id": "t-1", "name": "Mediana", "price": 0, "node_id": "n-1"},
                    {"id": "t-2", "name": "Grande", "price": 2000, "node_id": "n-2"},
                ],
            },
            {
                "topping_category_id": "tc-2",
                "name": "Extras",
                "min": 0,
                "max": 2,
                "options": [{"id": "t-3", "name": "Hierbabuena", "price": 500, "node_id": "n-3"}],
            },
        ],
    },
}

CATEGORIES_RESPONSE = {
    "status": "success",
    "message": "ok",
    "categories": [
        {"id": 1, "name": "Hamburguesas"},
        {"id": 2, "name": "Sushi"},
        {"id": 3, "name": "Mexicana"},
        {"id": 4, "name": "Alitas"},
    ],
}

FAVORITES_NOT_FOUND = {"status": "success", "message": "ok", "found": False, "stores": []}
FAVORITES_FOUND = {
    "status": "success",
    "message": "ok",
    "found": True,
    "stores": [
        {
            "store_id": PICANTE_STORE_ID,
            "store_name": "Picante House",
            "is_available": True,
            "rating": 4.7,
            "total_reviews": 1798,
        }
    ],
}

PAYMENT_METHODS_WITH_CARD = {
    "status": "success",
    "message": "ok",
    "payment_methods": [{"id": "pm-1", "type": "credit_card", "label": "Visa", "is_default": True}],
}
PAYMENT_METHODS_EMPTY = {"status": "success", "message": "ok", "payment_methods": []}

ORDER_HISTORY_EMPTY = {
    "status": "success",
    "message": "ok",
    "data": {"orders": [], "pagination": {"page": 1, "last_page": 1}},
}
ORDER_HISTORY_WITH_ORDERS = {
    "status": "success",
    "message": "ok",
    "data": {
        "orders": [
            {
                "order_id": 111,
                "created_at": "2026-12-09T20:00:00Z",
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
                "order_id": 110,
                "created_at": "2026-12-05T20:00:00Z",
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
                "order_id": 100,
                "created_at": "2026-10-01T20:00:00Z",
                "store": {"store_id": SUSHI_STORE_ID, "name": "Sushi Fuego"},
                "products": [
                    {
                        "id": "p-2001",
                        "store_id": SUSHI_STORE_ID,
                        "name": "Roll spicy tuna",
                        "units": 2,
                    }
                ],
            },
        ],
        "pagination": {"page": 1, "last_page": 1},
    },
}

CART_WRITE_OK = {"status": "success", "message": "Cart updated"}
PLACE_ORDER_OK = {
    "status": "success",
    "message": "Order placed",
    "order_id": 7770001,
    "order_status": "created",
}
MANUAL_CHECKOUT_URL = "https://www.rappi.com.co/checkout/magic-abc"
ADD_CARD_URL = "https://www.rappi.com.co/add-card/magic-def"

# Default answer per tool, so a test only overrides what it cares about.
DEFAULT_TOOL_RESPONSES: dict[str, Any] = {
    "whoami": WHOAMI_RESPONSE,
    "get_user_addresses": ADDRESSES_RESPONSE,
    "get_user_preferences": PREFERENCES_EMPTY,
    "get_user_payment_methods": PAYMENT_METHODS_WITH_CARD,
    "get_order_history": ORDER_HISTORY_EMPTY,
    "get_stores_categories": CATEGORIES_RESPONSE,
    "get_user_restaurant_stores": {"status": "success", "message": "ok", "stores": []},
    "get_favorite_restaurants": FAVORITES_NOT_FOUND,
    "search_stores_products_available": SEARCH_RESPONSE,
    "get_restaurant_store_products": STORE_MENU_RESPONSE,
    "get_restaurant_product_details": PRODUCT_DETAILS_RESPONSE,
    "create_shopping_cart": CART_WRITE_OK,
    "add_products_to_cart": CART_WRITE_OK,
    "view_cart": build_view_cart(45900),
    "add_user_preference": {"status": "success", "message": "saved"},
    "place_order": PLACE_ORDER_OK,
    "get_manual_checkout_link": build_link_response(MANUAL_CHECKOUT_URL),
    "get_add_card_link": build_link_response(ADD_CARD_URL),
    "get_active_orders": {"status": "success", "message": "ok", "active_orders": []},
    "get_order_status": {"status": "success", "message": "ok", "order_status": "on_the_way"},
}


# --- FAKES --------------------------------------------------------------------


# In-memory stand-in for the MCP transport: canned answers per tool and a log of every call.
class FakeMcpTransport:
    # Starts from the default guide-shaped answers; pass overrides for the tools a test cares about.
    def __init__(self, responses: dict[str, Any] | None = None) -> None:
        # 1. Deep copy so a test mutating an answer never leaks into the shared fixtures.
        self.responses: dict[str, Any] = copy.deepcopy(
            {**DEFAULT_TOOL_RESPONSES, **(responses or {})}
        )
        self.queued_responses: dict[str, deque[Any]] = defaultdict(deque)
        self.delays: dict[str, float] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    # Sets the answer for a tool: a dict, an exception to raise, or a callable taking the args.
    def set_response(self, tool_name: str, response: Any) -> None:
        self.responses[tool_name] = response

    # Answers the next calls of a tool in this order, then falls back to set_response.
    def queue_responses(self, tool_name: str, responses: Sequence[Any]) -> None:
        self.queued_responses[tool_name].extend(responses)

    # Makes a tool sleep before answering, to test timeouts and to interleave concurrent calls.
    def set_delay(self, tool_name: str, seconds: float) -> None:
        self.delays[tool_name] = seconds

    # Arguments of every call made to one tool, oldest first.
    def calls_to(self, tool_name: str) -> list[dict[str, Any]]:
        return [arguments for name, arguments in self.calls if name == tool_name]

    # Same contract as the real transport: tool name plus arguments in, the tool's dict out.
    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        # 1. Record a copy first, so a failing or slow call still shows up in the log.
        self.calls.append((name, copy.deepcopy(arguments)))
        if name in self.delays:
            await asyncio.sleep(self.delays[name])
        # 2. Queued answers win over the standing one, which lets a test script a sequence.
        if self.queued_responses[name]:
            response = self.queued_responses[name].popleft()
        else:
            response = self.responses.get(name)
        if response is None:
            raise AssertionError(f"FakeMcpTransport has no answer for {name}")
        if isinstance(response, BaseException):
            raise response
        if isinstance(response, Callable):
            return response(arguments)
        return copy.deepcopy(response)


# GenericFakeChatModel that accepts bind_tools, so it can drive a ReAct agent in tests.
class ToolCallingFakeChatModel(GenericFakeChatModel):
    # Tools are ignored: the scripted messages already contain the tool calls we want.
    def bind_tools(self, tools: Any, **kwargs: Any) -> "ToolCallingFakeChatModel":
        return self


# Builds a fake chat model that answers with these messages, in order.
def scripted_chat_model(messages: Sequence[AIMessage | str]) -> ToolCallingFakeChatModel:
    return ToolCallingFakeChatModel(messages=iter(list(messages)))


# An AIMessage that asks for one tool call, the way a real model would.
def tool_call_message(tool_name: str, arguments: dict[str, Any], call_id: str) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": tool_name, "args": arguments, "id": call_id}])
