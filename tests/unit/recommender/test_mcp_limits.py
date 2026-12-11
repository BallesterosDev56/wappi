from __future__ import annotations

import pytest

from api.ordering.mcp_gateway import McpCallError, McpGateway, McpWriteBlockedError
from api.ordering.recommender.candidates import build_candidates
from api.ordering.tools.catalog_tools import (
    MAX_SEARCH_PRODUCTS,
    MAX_SEARCH_STORES,
    FindFoodArgs,
    StoreMenuArgs,
    find_food,
    get_store_menu,
)
from api.ordering.tools.profile_tools import MAX_USUAL_STORE_LOOKUPS, reorder_usual
from api.ordering.tools.registry import EmptyArgs
from tests.unit.recommender.fakes import (
    HOME_ADDRESS_ID,
    HOME_LAT,
    HOME_LNG,
    PICANTE_STORE_ID,
    IsolatedMcpTransport,
    make_tool_context,
    product_fixture,
    store_fixture,
)

pytestmark = pytest.mark.anyio


async def test_mcp_search_enforces_store_and_product_limits_and_types() -> None:
    transport = IsolatedMcpTransport()
    ctx = make_tool_context(transport)
    await find_food(ctx, FindFoodArgs(query="picante"))

    sent = transport.calls_to("search_stores_products_available")[0]
    assert sent["max_stores"] == MAX_SEARCH_STORES == 5
    assert sent["max_products"] == MAX_SEARCH_PRODUCTS == 5
    assert sent["delivery_now_only"] is True
    assert sent["vertical"] == "restaurant"
    assert isinstance(sent["lat"], float) and sent["lat"] == HOME_LAT
    assert isinstance(sent["lng"], float) and sent["lng"] == HOME_LNG


async def test_mcp_menu_coerces_store_and_coords_to_strings_and_strips_user_id() -> None:
    transport = IsolatedMcpTransport()
    gateway = McpGateway(transport=transport, writes_enabled=False)
    await gateway.call(
        "get_restaurant_store_products",
        {
            "store_id": PICANTE_STORE_ID,
            "lat": HOME_LAT,
            "lng": HOME_LNG,
            "user_id": 999999,
        },
    )
    sent = transport.calls_to("get_restaurant_store_products")[0]
    assert sent == {
        "store_id": str(PICANTE_STORE_ID),
        "lat": str(HOME_LAT),
        "lng": str(HOME_LNG),
    }
    assert "user_id" not in sent


async def test_mcp_writes_disabled_blocks_all_state_mutations() -> None:
    transport = IsolatedMcpTransport()
    gateway = McpGateway(transport=transport, writes_enabled=False)
    for write_tool in ("create_shopping_cart", "add_products_to_cart", "place_order"):
        with pytest.raises(McpWriteBlockedError):
            await gateway.call(
                write_tool,
                {
                    "store_id": PICANTE_STORE_ID,
                    "address_id": HOME_ADDRESS_ID,
                    "store_type": "restaurant",
                },
            )
    assert transport.calls == []


async def test_mcp_read_timeout_retries_once_and_write_never_retries() -> None:
    transport = IsolatedMcpTransport()
    transport.set_delay("get_restaurant_store_products", 0.15)
    ctx = make_tool_context(transport, read_timeout_s=0.02)
    store_ref = ctx.catalog_refs.add_store(PICANTE_STORE_ID, "restaurant")

    with pytest.raises(McpCallError):
        await get_store_menu(ctx, StoreMenuArgs(store_ref=store_ref))
    assert len(transport.calls_to("get_restaurant_store_products")) == 2

    write_transport = IsolatedMcpTransport({"create_shopping_cart": RuntimeError("502")})
    gateway = McpGateway(transport=write_transport, writes_enabled=True)
    with pytest.raises(McpCallError):
        await gateway.call("create_shopping_cart", {"store_id": 1, "address_id": 2})
    assert len(write_transport.calls_to("create_shopping_cart")) == 1


async def test_mcp_reorder_usual_caps_store_lookups_and_tolerates_partial_failures() -> None:
    orders = [
        {
            "order_id": 100 + idx,
            "store": {"store_id": 900000 + idx, "name": f"Tienda {idx}"},
            "products": [
                {"id": f"p-{idx}", "store_id": 900000 + idx, "name": f"Plato {idx}", "units": 1}
            ],
        }
        for idx in range(1, 7)
    ]

    def menu_handler(args: dict) -> dict:
        if args["store_id"] == "900001":
            raise RuntimeError("menu timeout")
        return {
            "products": [
                product_fixture("p-1", "Plato 1", 21000),
                product_fixture("p-2", "Plato 2", 22000),
            ]
        }

    transport = IsolatedMcpTransport(
        {
            "get_order_history": {"status": "success", "data": {"orders": orders}},
            "get_restaurant_store_products": menu_handler,
        }
    )
    ctx = make_tool_context(transport)
    result = await reorder_usual(ctx, EmptyArgs())

    menu_calls = transport.calls_to("get_restaurant_store_products")
    assert len({call["store_id"] for call in menu_calls}) <= MAX_USUAL_STORE_LOOKUPS
    assert result.data["usual"] is None
    assert "no está disponible" in result.summary.lower()


def test_mcp_build_candidates_ignores_malformed_and_duplicate_products() -> None:
    search = {
        "stores": [
            store_fixture(
                PICANTE_STORE_ID,
                "Picante House",
                [
                    {"name": "Sin id", "price": 10000, "in_stock": True},
                    {
                        "id": "p-bad-price",
                        "name": "Precio texto",
                        "price": "10000",
                        "in_stock": True,
                    },
                    {"id": "p-neg", "name": "Negativo", "price": -50, "in_stock": True},
                    product_fixture("p-ok", "Taco válido", 20000),
                    product_fixture("p-ok", "Taco válido duplicado", 20000),
                ],
            )
        ]
    }
    candidates = build_candidates(search, allergies=[], budget=None)
    assert [(c.ref, c.product_id) for c in candidates] == [("p1", "p-ok")]
