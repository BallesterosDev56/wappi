from __future__ import annotations

import time
from typing import Any

from pydantic import BaseModel

from api.ordering.recommender.candidates import build_candidates
from api.ordering.recommender.validation import validate_picks

from .context import ToolContext, ToolResult

_MENU_CACHE: dict[tuple[Any, float, float], tuple[float, dict[str, Any]]] = {}


def _payload(response: dict[str, Any], key: str) -> Any:
    return response.get(key, response.get("data", {}).get(key, []))


def _fence(text: str) -> str:
    return f"<datos_tienda>{text}</datos_tienda>"


class FindFoodArgs(BaseModel):
    query: str | None = None
    mood: str | None = None
    budget: int | None = None
    people: int | None = None


class StoreMenuArgs(BaseModel):
    store_ref: str
    query: str | None = None


class ProductOptionsArgs(BaseModel):
    product_ref: str


async def find_food(ctx: ToolContext, args: FindFoodArgs) -> ToolResult:
    query = args.query
    if not query and args.mood:
        categories = _payload(await ctx.gateway.call("get_stores_categories", {}), "categories")
        names = [str(c.get("name", "")) for c in categories]
        mapped = await ctx.map_mood(args.mood, names)
        query = " ".join(mapped) or args.mood
    if not query:
        query = "comida"
    budget = args.budget if args.budget is not None else ctx.budget
    result = await ctx.gateway.call(
        "search_stores_products_available",
        {
            "lat": ctx.lat,
            "lng": ctx.lng,
            "query": query,
            "vertical": "restaurant",
            "max_stores": 5,
            "max_products": 5,
            "delivery_now_only": True,
        },
    )
    candidates = build_candidates(result, ctx.allergies, budget)
    picks = await ctx.align_picks(candidates, args.mood, budget)
    chosen = validate_picks(picks, candidates)[:5]
    options = []
    stores: dict[str, dict[str, Any]] = {}
    for pick in chosen:
        store_ref = ctx.catalog_refs.add_store(
            pick.candidate.store_id, pick.candidate.store_type or ctx.store_type
        )
        stores.setdefault(store_ref, {"ref": store_ref, "name": pick.candidate.store_name})
        ref = ctx.catalog_refs.add_product(
            pick.candidate.product_id,
            pick.candidate.store_id,
            pick.candidate.store_type or ctx.store_type,
            pick.candidate.price,
        )
        options.append(
            {
                "ref": ref,
                "name": pick.candidate.name,
                "price": pick.candidate.price,
                "reason": pick.reason,
                "store_name": pick.candidate.store_name,
                "store_ref": store_ref,
                "eta": pick.candidate.eta,
                "rating": pick.candidate.rating,
                "image_url": pick.candidate.image_url,
            }
        )
    text = "; ".join(f"{o['ref']}: {o['name']} ({o['price']})" for o in options)
    store_text = "; ".join(f"{s['ref']}: {s['name']}" for s in stores.values())
    summary = f"Tiendas: {store_text}. Productos: {text}" if store_text else text
    return ToolResult(_fence(summary), {"options": options, "stores": list(stores.values())})


async def get_store_menu(ctx: ToolContext, args: StoreMenuArgs) -> ToolResult:
    store = ctx.catalog_refs.resolve_store(args.store_ref)
    key = (store.store_id, ctx.lat, ctx.lng)
    now = time.monotonic()
    cached = _MENU_CACHE.get(key)
    response = (
        cached[1]
        if cached and now - cached[0] < 600
        else await ctx.gateway.call(
            "get_restaurant_store_products",
            {"store_id": str(store.store_id), "lat": str(ctx.lat), "lng": str(ctx.lng)},
        )
    )
    _MENU_CACHE[key] = (now, response)
    products = _payload(response, "products")
    if args.query:
        needle = args.query.lower()
        products = [
            p
            for p in products
            if needle in str(p.get("name", "")).lower()
            or needle in str(p.get("description", "")).lower()
        ]
    options = []
    for p in products[:5]:
        ref = ctx.catalog_refs.add_product(
            p.get("id"), store.store_id, store.store_type, int(p.get("price", 0))
        )
        options.append(
            {
                "ref": ref,
                "name": p.get("name", ""),
                "price": p.get("price", 0),
                "description": p.get("description", ""),
                "has_toppings": p.get("has_toppings", False),
            }
        )
    return ToolResult(
        _fence("; ".join(f"{x['ref']}: {x['name']} ({x['price']})" for x in options)),
        {"options": options, "store_ref": args.store_ref},
    )


async def get_product_options(ctx: ToolContext, args: ProductOptionsArgs) -> ToolResult:
    product = ctx.catalog_refs.resolve_product(args.product_ref)
    response = await ctx.gateway.call(
        "get_restaurant_product_details",
        {
            "store_id": str(product.store_id),
            "product_id": str(product.product_id),
            "lat": str(ctx.lat),
            "lng": str(ctx.lng),
        },
    )
    detail = _payload(response, "product") or {}
    groups = [g for g in detail.get("toppings", []) if int(g.get("min", 0)) >= 1]
    data_groups = [
        {
            "name": g.get("name", ""),
            "min": g.get("min"),
            "max": g.get("max"),
            "options": g.get("options", []),
        }
        for g in groups
    ]
    return ToolResult(
        _fence(
            "; ".join(
                f"{g['name']}: " + ", ".join(str(o.get("name", "")) for o in g["options"])
                for g in data_groups
            )
        ),
        {
            "product": {
                "ref": args.product_ref,
                "name": detail.get("name"),
                "price": detail.get("price", product.price),
            },
            "groups": data_groups,
        },
    )
