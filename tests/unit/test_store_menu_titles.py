import pytest

from api.ordering.tools.catalog_refs import CatalogRefs
from api.ordering.tools.catalog_tools import StoreMenuArgs, get_store_menu
from api.ordering.tools.context import ToolContext

# Shape the real get_restaurant_store_products returned on 2026-12-11: names live in 'title'.
REAL_MENU_RESPONSE = {
    "status": "ok",
    "message": "",
    "products": [
        {"id": 1790514, "title": "Pizza pepperoni", "store_id": 9, "price": 53000.0},
        {"id": 1790445, "title": "Empanada bondiola", "store_id": 9, "price": 9000.0},
        {"id": 1790500, "title": "Pizza de maní", "store_id": 9, "price": 50000.0},
    ],
    "offers": [],
    "store_type": "restaurant",
}


# Answers the menu call with the real response shape and records nothing else.
class MenuGatewayFake:
    async def call(self, tool_name, arguments):
        assert tool_name == "get_restaurant_store_products"
        return REAL_MENU_RESPONSE


# Builds a tool context with one known store ref and the given allergies.
def build_context(allergies: list[str]) -> tuple[ToolContext, str]:
    refs = CatalogRefs()
    store_ref = refs.add_store(9, "restaurant")
    ctx = ToolContext(
        gateway=MenuGatewayFake(), user_id=None, address_id=None, lat=4.6, lng=-74.0,
        store_type="restaurant", catalog_refs=refs, allergies=allergies, budget=None,
        confirmation=None, align_picks=None, map_mood=None,
    )
    return ctx, store_ref


@pytest.mark.asyncio
async def test_menu_search_matches_dishes_named_in_title():
    ctx, store_ref = build_context([])
    result = await get_store_menu(ctx, StoreMenuArgs(store_ref=store_ref, query="Pizza Pepperoni"))
    assert [o["name"] for o in result.data["options"]] == ["Pizza pepperoni"]
    assert "Pizza pepperoni" in result.summary


@pytest.mark.asyncio
async def test_menu_without_matches_says_so_to_the_agent():
    ctx, store_ref = build_context([])
    result = await get_store_menu(ctx, StoreMenuArgs(store_ref=store_ref, query="sushi"))
    assert result.data["options"] == []
    assert "Sin productos para 'sushi'" in result.summary


@pytest.mark.asyncio
async def test_menu_drops_allergen_dishes_named_in_title():
    ctx, store_ref = build_context(["maní"])
    result = await get_store_menu(ctx, StoreMenuArgs(store_ref=store_ref))
    names = [o["name"] for o in result.data["options"]]
    assert names == ["Pizza pepperoni", "Empanada bondiola"]
