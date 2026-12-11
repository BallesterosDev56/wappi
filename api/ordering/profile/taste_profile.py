from collections import Counter
from typing import Any

# --- CONSTANTS ----------------------------------------------------------------

DEFAULT_BUDGET = None


# --- HELPERS ------------------------------------------------------------------


# Order list of a get_order_history answer, newest first.
def extract_orders(history_response: dict[str, Any]) -> list[dict[str, Any]]:
    return (history_response.get("data") or {}).get("orders") or []


# Items ordered before, most repeated first (each order counts once per item).
def build_usual_items(orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    counts: Counter[tuple[int, str]] = Counter()
    names: dict[tuple[int, str], str] = {}
    for order in orders:
        order_store_id = (order.get("store") or {}).get("store_id")
        for product in order.get("products") or []:
            key = (product.get("store_id", order_store_id), str(product["id"]))
            counts[key] += 1
            names.setdefault(key, product.get("name", ""))
    return [
        {
            "store_id": store_id,
            "product_id": product_id,
            "name": names[(store_id, product_id)],
            "count": count,
        }
        for (store_id, product_id), count in counts.most_common()
    ]


# Favorite stores with how many past orders went to each, most ordered first.
def build_favorite_stores(
    favorites_response: dict[str, Any], orders: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    orders_per_store = Counter((o.get("store") or {}).get("store_id") for o in orders)
    favorites = [
        {
            "store_id": s["store_id"],
            "name": s.get("store_name", ""),
            "orders": orders_per_store[s["store_id"]],
        }
        for s in favorites_response.get("stores") or []
    ]
    return sorted(favorites, key=lambda store: store["orders"], reverse=True)


# --- PROFILE ------------------------------------------------------------------


# Builds the taste profile JSON from the three MCP reads (cold_start when all are empty).
def build_taste_profile(
    preferences_response: dict[str, Any],
    history_response: dict[str, Any],
    favorites_response: dict[str, Any],
) -> dict[str, Any]:
    preferences = preferences_response.get("data") or {}
    orders = extract_orders(history_response)
    usual_items = build_usual_items(orders)
    favorite_stores = build_favorite_stores(favorites_response, orders)
    return {
        "constraints": {
            "allergies": list(preferences.get("allergies") or []),
            "dietetic_restrictions": list(preferences.get("dietetic_restrictions") or []),
        },
        "budget": DEFAULT_BUDGET,
        "family_group": None,
        "taste": list(preferences.get("taste") or []),
        "favorite_stores": favorite_stores,
        "usual_items": usual_items,
        "cold_start": not (orders or preferences or favorite_stores),
    }
