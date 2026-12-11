from collections import defaultdict
from dataclasses import dataclass
from typing import Any

# --- CONSTANTS ----------------------------------------------------------------

RECENCY_DECAY_PER_ORDER = 0.8


# --- MODELS -------------------------------------------------------------------


# The "lo de siempre" item, with the price taken from the live menu.
@dataclass(frozen=True)
class UsualOrder:
    store_id: int
    product_id: str
    name: str
    price: int


# --- HELPERS ------------------------------------------------------------------


# Pulls the order list out of a get_order_history answer (newest first).
def extract_orders(history_response: dict[str, Any]) -> list[dict[str, Any]]:
    return (history_response.get("data") or {}).get("orders") or []


# Sums a recency weight per (store_id, product_id): newest order weighs 1, older ones decay.
def score_items(orders: list[dict[str, Any]]) -> dict[tuple[int, str], float]:
    scores: dict[tuple[int, str], float] = defaultdict(float)
    for position, order in enumerate(orders):
        weight = RECENCY_DECAY_PER_ORDER**position
        order_store_id = (order.get("store") or {}).get("store_id")
        for product in order.get("products") or []:
            store_id = product.get("store_id", order_store_id)
            scores[(store_id, str(product["id"]))] += weight
    return scores


# Finds a product in a live menu answer, only when it is still in stock.
def find_in_menu(menu: dict[str, Any] | None, product_id: str) -> dict[str, Any] | None:
    for product in (menu or {}).get("products") or []:
        if str(product.get("id")) == product_id and product.get("in_stock", True):
            return product
    return None


# --- USUAL ORDER --------------------------------------------------------------


# Picks the top recency-weighted item and revalidates it on the live menu (None if no history).
def compute_usual_order(
    history_response: dict[str, Any], menus_by_store: dict[int, dict[str, Any]]
) -> UsualOrder | None:
    scores = score_items(extract_orders(history_response))
    if not scores:
        return None
    # 1. Ties go to the first item seen, which is the more recent one.
    store_id, product_id = max(scores, key=scores.__getitem__)
    # 2. If the item left the menu there is no usual order; we never swap in a different dish.
    product = find_in_menu(menus_by_store.get(store_id), product_id)
    if product is None:
        return None
    return UsualOrder(store_id, product_id, product["name"], product["price"])
