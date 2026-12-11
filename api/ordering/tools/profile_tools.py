from __future__ import annotations

import asyncio
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from api.ordering.recommender.candidates import mentions_allergen, normalize_text
from api.ordering.recommender.usual_order import (
    compute_usual_order,
    extract_orders,
    find_in_menu,
    score_items,
)

from .catalog_tools import fetch_store_menu
from .context import ToolContext, ToolResult

MAX_USUAL_STORE_LOOKUPS = 3
MAX_PREFERENCE_VALUE_LEN = 200

PreferenceKey = Literal[
    "allergies",
    "budget",
    "communication_style",
    "dietetic_restrictions",
    "family_group",
    "others",
    "portions",
    "taste",
]


class PreferenceArgs(BaseModel):
    key: PreferenceKey
    value: str = Field(min_length=1, max_length=MAX_PREFERENCE_VALUE_LEN)

    @field_validator("value")
    @classmethod
    def _strip_non_empty(cls, raw: str) -> str:
        cleaned = raw.strip()
        if not cleaned:
            raise ValueError("preference value cannot be blank")
        return cleaned


def _top_store_ids(orders: list[dict[str, Any]], limit: int = MAX_USUAL_STORE_LOOKUPS) -> list[int]:
    scores = score_items(orders)
    best_by_store: dict[int, float] = {}
    for (store_id, _product_id), score in scores.items():
        if store_id is None:
            continue
        if store_id not in best_by_store or score > best_by_store[store_id]:
            best_by_store[store_id] = score
    ranked = sorted(best_by_store, key=best_by_store.__getitem__, reverse=True)
    return ranked[:limit]


async def reorder_usual(ctx: ToolContext, args: BaseModel) -> ToolResult:
    history = await ctx.gateway.call("get_order_history", {})
    orders = extract_orders(history)
    if not orders:
        return ToolResult("No hay historial; puedo recomendarte algo.", {"usual": None})

    store_ids = _top_store_ids(orders)
    if not store_ids:
        return ToolResult("Puedo recomendarte algo de tus pedidos anteriores.", {"usual": None})

    responses = await asyncio.gather(
        *(fetch_store_menu(ctx, store_id) for store_id in store_ids),
        return_exceptions=True,
    )
    menus_by_store = {
        store_id: response
        for store_id, response in zip(store_ids, responses, strict=True)
        if isinstance(response, dict)
    }
    usual = compute_usual_order(history, menus_by_store)
    if usual is None:
        return ToolResult(
            "Tu plato habitual no está disponible ahora; puedo recomendarte algo similar.",
            {"usual": None},
        )

    normalized_allergies = [normalize_text(a).strip() for a in ctx.allergies if a.strip()]
    product = find_in_menu(menus_by_store.get(usual.store_id), usual.product_id) or {
        "name": usual.name,
        "description": "",
    }
    if mentions_allergen(product, normalized_allergies):
        return ToolResult(
            "Tu plato habitual contiene un alérgeno declarado; puedo recomendarte otra opción.",
            {"usual": None},
        )
    if ctx.budget is not None and usual.price > ctx.budget:
        return ToolResult(
            "Tu plato habitual supera tu presupuesto actual; puedo recomendarte otra opción.",
            {"usual": None},
        )

    store_ref = ctx.catalog_refs.add_store(usual.store_id, ctx.store_type)
    product_ref = ctx.catalog_refs.add_product(
        usual.product_id, usual.store_id, ctx.store_type, usual.price
    )
    summary = (
        f"<datos_tienda>{product_ref}: {usual.name} "
        f"({usual.price}) en {store_ref}</datos_tienda>"
    )
    return ToolResult(
        summary,
        {
            "usual": {
                "ref": product_ref,
                "store_ref": store_ref,
                "name": usual.name,
                "price": usual.price,
            }
        },
    )


async def save_preference(ctx: ToolContext, args: PreferenceArgs) -> ToolResult:
    response = await ctx.gateway.call(
        "add_user_preference", {"key": args.key, "value": args.value}
    )
    status = str(response.get("status", "success"))
    if status.lower() == "error":
        return ToolResult(
            f"No se pudo guardar la preferencia en {args.key}.",
            {"status": "error", "saved": None},
        )
    return ToolResult(
        f"Preferencia guardada en {args.key}: {args.value}.",
        {"status": status, "saved": {"key": args.key, "value": args.value}},
    )


async def request_order_confirmation(ctx: ToolContext, args: BaseModel) -> ToolResult:
    outcome = await ctx.confirmation.propose(
        user_id=ctx.user_id,
        channel="whatsapp",
        store_type=ctx.store_type,
        address_id=ctx.address_id,
    )
    value = getattr(
        outcome, "outcome", outcome.get("outcome") if isinstance(outcome, dict) else None
    )
    return ToolResult(f"Confirmación: {value}", {"outcome": value})
