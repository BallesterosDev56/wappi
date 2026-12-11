from __future__ import annotations

import time
from typing import Any

from pydantic import BaseModel

from api.ordering.recommender.candidates import (
    build_candidates,
    mentions_allergen,
    normalize_text,
)
from api.ordering.recommender.validation import PersonalizationContext, validate_picks

from .context import ToolContext, ToolResult

MENU_CACHE_TTL_S = 600
MAX_MENU_CACHE_ENTRIES = 128
MAX_SEARCH_STORES = 5
MAX_SEARCH_PRODUCTS = 5
MAX_OPTIONS = 5

_MENU_CACHE: dict[tuple[int, str, float, float], tuple[float, dict[str, Any]]] = {}


def _payload(response: dict[str, Any], key: str) -> Any:
    return response.get(key, response.get("data", {}).get(key, []))


def _fence(text: str) -> str:
    return f"<datos_tienda>{text}</datos_tienda>"


def _gateway_scope_id(gateway: Any) -> int:
    return id(getattr(gateway, "transport", gateway))


async def fetch_store_menu(ctx: ToolContext, store_id: Any) -> dict[str, Any]:
    """Fetch a restaurant menu with bounded per-transport TTL caching."""
    key = (_gateway_scope_id(ctx.gateway), str(store_id), float(ctx.lat), float(ctx.lng))
    now = time.monotonic()
    cached = _MENU_CACHE.get(key)
    if cached and now - cached[0] < MENU_CACHE_TTL_S:
        return cached[1]
    response = await ctx.gateway.call(
        "get_restaurant_store_products",
        {"store_id": str(store_id), "lat": str(ctx.lat), "lng": str(ctx.lng)},
    )
    if len(_MENU_CACHE) >= MAX_MENU_CACHE_ENTRIES:
        oldest_key = next(iter(_MENU_CACHE))
        _MENU_CACHE.pop(oldest_key, None)
    _MENU_CACHE[key] = (now, response)
    return response


def _build_effective_mood(
    mood: str | None,
    taste: list[str],
    dietetic_restrictions: list[str],
    people: int | None,
) -> str | None:
    parts: list[str] = []
    if mood:
        parts.append(mood)
    if taste:
        parts.append("gustos: " + ", ".join(taste[:3]))
    if dietetic_restrictions:
        parts.append("dieta: " + ", ".join(dietetic_restrictions[:3]))
    if people is not None and people > 1:
        parts.append(f"para {people} personas")
    return "; ".join(parts) if parts else None


def _describe_empty_search(search_result: dict[str, Any]) -> tuple[str, str]:
    stores = search_result.get("stores") or []
    if not stores or search_result.get("match") is False:
        return "no_results", "No encontré platos disponibles ahora para esa búsqueda."
    if not any(store.get("delivery_now") for store in stores):
        return "stores_closed", "Las tiendas encontradas están cerradas en este momento."
    return (
        "filtered_out",
        "No quedaron opciones disponibles dentro de tu presupuesto o sin tus alérgenos.",
    )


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
    if not query:
        mood_source = args.mood or (" ".join(ctx.taste[:2]) if ctx.taste else None)
        if mood_source:
            categories = _payload(await ctx.gateway.call("get_stores_categories", {}), "categories")
            names = [str(c.get("name", "")) for c in categories]
            mapped = await ctx.map_mood(mood_source, names)
            query = " ".join(mapped) or mood_source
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
            "max_stores": MAX_SEARCH_STORES,
            "max_products": MAX_SEARCH_PRODUCTS,
            "delivery_now_only": True,
        },
    )
    candidates = build_candidates(result, ctx.allergies, budget)
    usual_keys = frozenset(
        (int(item["store_id"]), str(item["product_id"]))
        for item in ctx.usual_items
        if item.get("store_id") is not None and item.get("product_id") is not None
    )
    personalization = PersonalizationContext(
        taste=tuple(ctx.taste),
        dietetic_restrictions=tuple(ctx.dietetic_restrictions),
        favorite_store_ids=frozenset(int(store_id) for store_id in ctx.favorite_store_ids),
        usual_product_keys=usual_keys,
        people=args.people,
    )
    effective_mood = _build_effective_mood(
        args.mood, ctx.taste, ctx.dietetic_restrictions, args.people
    )
    picks = await ctx.align_picks(candidates, effective_mood, budget)
    chosen = validate_picks(picks, candidates, context=personalization)[:MAX_OPTIONS]
    if not chosen:
        empty_reason, empty_message = _describe_empty_search(result)
        return ToolResult(
            _fence(empty_message),
            {
                "options": [],
                "stores": [],
                "empty_reason": empty_reason,
                "match": result.get("match"),
            },
        )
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
    response = await fetch_store_menu(ctx, store.store_id)
    normalized_allergies = [normalize_text(a).strip() for a in ctx.allergies if a.strip()]
    products = [
        p
        for p in _payload(response, "products")
        if p.get("in_stock", True) and not mentions_allergen(p, normalized_allergies)
    ]
    if args.query:
        needle = args.query.lower()
        products = [
            p
            for p in products
            if needle in str(p.get("name", "")).lower()
            or needle in str(p.get("description", "")).lower()
        ]
    options = []
    for p in products[:MAX_OPTIONS]:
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
