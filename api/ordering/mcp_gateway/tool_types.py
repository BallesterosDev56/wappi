"""Tool allow-list and argument normalization for the Rappi MCP API."""

from __future__ import annotations

from typing import Any

READ_ONLY_TOOLS = frozenset(
    {
        "whoami",
        "get_user_addresses",
        "get_user_preferences",
        "get_user_payment_methods",
        "get_order_history",
        "get_stores_categories",
        "get_user_restaurant_stores",
        "get_favorite_restaurants",
        "search_stores_products_available",
        "get_restaurant_store_products",
        "get_restaurant_product_details",
        "view_cart",
        "get_active_orders",
        "get_order_status",
        "get_ordering_playbook",
    }
)

_CART_TOOLS = frozenset({"create_shopping_cart", "add_products_to_cart"})
_PRODUCT_TOOLS = frozenset(
    {"get_restaurant_store_products", "get_restaurant_product_details"}
)


def normalize_arguments(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Return a copy with the MCP-specific scalar types enforced."""
    normalized = dict(arguments)
    normalized.pop("user_id", None)

    if tool_name in _CART_TOOLS or tool_name == "search_stores_products_available":
        for key in ("store_id", "address_id"):
            if key in normalized and normalized[key] is not None:
                normalized[key] = int(normalized[key])

    if tool_name == "search_stores_products_available":
        for key in ("lat", "lng"):
            if key in normalized and normalized[key] is not None:
                normalized[key] = float(normalized[key])

    if tool_name in _PRODUCT_TOOLS:
        for key in ("store_id", "product_id", "lat", "lng"):
            if key in normalized and normalized[key] is not None:
                normalized[key] = str(normalized[key])

    return normalized
