import re
import uuid
from typing import Any

import pytest

from tests.acceptance.fakes import (
    FAKE_ACCESS_TOKEN,
    FAKE_RAPPI_USER_ID,
    FAKE_WA_ID,
    HOME_ADDRESS,
    HOME_ADDRESS_ID,
    ORDER_HISTORY_EMPTY,
    PICANTE_STORE_ID,
    STORE_TYPE,
    FakeMcpTransport,
)

pytestmark = pytest.mark.anyio

# --- CONSTANTS ----------------------------------------------------------------

LLM_TOOL_NAMES = {
    "find_food",
    "get_store_menu",
    "get_product_options",
    "update_cart",
    "view_cart",
    "reorder_usual",
    "save_preference",
    "request_order_confirmation",
}
REAL_ID_PATTERN = re.compile(r"p-\d{4}|9000\d\d|5551")
MAX_RESULTS = 5


# --- MODELS -------------------------------------------------------------------


# Stand-in for OrderConfirmationService: records proposals and never charges.
class FakeConfirmation:
    # Starts with no proposals recorded.
    def __init__(self) -> None:
        self.proposals: list[dict[str, Any]] = []

    # Records the proposal and answers like a fresh PENDING intent.
    async def propose(self, **kwargs: Any) -> Any:
        from types import SimpleNamespace

        self.proposals.append(kwargs)
        return SimpleNamespace(outcome="PENDING", link=None, intent_id=uuid.uuid4(), total=45900)


# --- HELPERS ------------------------------------------------------------------


# Picks the first two candidates with a reason, like the alignment model would.
async def fake_align_picks(candidates: list, mood: str | None, budget: int | None) -> list[dict]:
    return [{"ref": candidate.ref, "reason": "rico y picante"} for candidate in candidates[:2]]


# Maps any mood to the first category name it is offered.
async def fake_map_mood(mood: str, category_names: list[str]) -> list[str]:
    fake_map_mood.seen_categories = category_names
    return category_names[:1]


# A tool context over the fake MCP, with the home address active.
def build_context(transport: FakeMcpTransport, **overrides: Any) -> Any:
    from api.ordering.mcp_gateway import McpGateway
    from api.ordering.tools import CatalogRefs, ToolContext

    values = {
        "gateway": McpGateway(transport=transport, writes_enabled=True),
        "user_id": uuid.uuid4(),
        "address_id": HOME_ADDRESS_ID,
        "lat": HOME_ADDRESS["lat"],
        "lng": HOME_ADDRESS["lng"],
        "store_type": STORE_TYPE,
        "catalog_refs": CatalogRefs(),
        "allergies": [],
        "budget": None,
        "confirmation": FakeConfirmation(),
        "align_picks": fake_align_picks,
        "map_mood": fake_map_mood,
    }
    values.update(overrides)
    return ToolContext(**values)


# Runs one LLM tool by name with validated arguments.
async def run_tool(name: str, context: Any, arguments: dict[str, Any] | None = None) -> Any:
    from api.ordering.tools import LLM_TOOLS

    spec = LLM_TOOLS[name]
    return await spec.run(context, spec.args_schema.model_validate(arguments or {}))


# --- TESTS: REGISTRY ----------------------------------------------------------


# Exactly the 8 SPEC tools are exposed to the LLM, and place_order is not one of them.
def test_registry_exposes_exactly_eight_tools() -> None:
    from api.ordering.tools import LLM_TOOLS

    assert set(LLM_TOOLS) == LLM_TOOL_NAMES
    assert "place_order" not in LLM_TOOLS
    for name, spec in LLM_TOOLS.items():
        assert spec.name == name
        assert spec.description


# --- TESTS: CATALOG REFS ------------------------------------------------------


# Refs are short, typed and resolve back to the real ids; unknown or mistyped refs fail.
def test_catalog_refs_translate_and_validate() -> None:
    from api.ordering.tools import CatalogRefs, InvalidRefError

    refs = CatalogRefs()
    store_ref = refs.add_store(PICANTE_STORE_ID, STORE_TYPE)
    product_ref = refs.add_product("p-1001", PICANTE_STORE_ID, STORE_TYPE, 28000)
    address_ref = refs.add_address(HOME_ADDRESS_ID, "Casa")
    assert (store_ref, product_ref, address_ref) == ("s1", "p1", "a1")
    assert refs.resolve_product("p1").product_id == "p-1001"
    assert refs.resolve_store("s1").store_id == PICANTE_STORE_ID
    assert refs.resolve_address("a1").address_id == HOME_ADDRESS_ID
    for bad_call in (
        lambda: refs.resolve_product("p9"),
        lambda: refs.resolve_product("s1"),
        lambda: refs.resolve_store("p-1001"),
        lambda: refs.resolve_address("a2"),
    ):
        with pytest.raises(InvalidRefError):
            bad_call()


# Refs survive a round trip through plain data, so they can live in the graph state.
def test_catalog_refs_round_trip_through_plain_data() -> None:
    from api.ordering.tools import CatalogRefs

    refs = CatalogRefs()
    refs.add_product("p-1001", PICANTE_STORE_ID, STORE_TYPE, 28000)
    restored = CatalogRefs.from_dict(refs.to_dict())
    assert restored.resolve_product("p1").price == 28000


# --- TESTS: TOOLS -------------------------------------------------------------


# find_food returns at most 5 compact options with short refs and third-party text fenced.
async def test_find_food_returns_compact_summary_with_refs() -> None:
    transport = FakeMcpTransport()
    context = build_context(transport)
    result = await run_tool("find_food", context, {"query": "algo picante"})
    assert "<datos_tienda>" in result.summary and "</datos_tienda>" in result.summary
    assert not REAL_ID_PATTERN.search(result.summary)
    assert re.search(r"\bp\d+\b", result.summary)
    assert 1 <= len(result.data["options"]) <= MAX_RESULTS
    first_ref = result.data["options"][0]["ref"]
    assert context.catalog_refs.resolve_product(first_ref).product_id.startswith("p-")
    search_args = transport.calls_to("search_stores_products_available")[0]
    assert search_args["lat"] == HOME_ADDRESS["lat"]


# find_food never offers a product with a declared allergen.
async def test_find_food_filters_allergies() -> None:
    context = build_context(FakeMcpTransport(), allergies=["maní"])
    result = await run_tool("find_food", context, {"query": "picante"})
    names = " ".join(option["name"] for option in result.data["options"]).lower()
    assert "pad thai" not in names


# A mood without a dish is mapped to the closed list of Rappi categories.
async def test_find_food_maps_mood_to_categories() -> None:
    transport = FakeMcpTransport()
    context = build_context(transport)
    await run_tool("find_food", context, {"mood": "tengo antojo de algo rico"})
    assert len(transport.calls_to("get_stores_categories")) == 1
    assert fake_map_mood.seen_categories == ["Hamburguesas", "Sushi", "Mexicana", "Alitas"]


# get_store_menu translates the store ref into the real id, sent as text.
async def test_get_store_menu_translates_store_ref() -> None:
    transport = FakeMcpTransport()
    context = build_context(transport)
    store_ref = context.catalog_refs.add_store(PICANTE_STORE_ID, STORE_TYPE)
    result = await run_tool("get_store_menu", context, {"store_ref": store_ref})
    assert transport.calls_to("get_restaurant_store_products")[0]["store_id"] == str(
        PICANTE_STORE_ID
    )
    assert "<datos_tienda>" in result.summary
    assert not REAL_ID_PATTERN.search(result.summary)


# An invented store ref never reaches the MCP.
async def test_invalid_ref_never_reaches_the_mcp() -> None:
    from api.ordering.tools import InvalidRefError

    transport = FakeMcpTransport()
    with pytest.raises(InvalidRefError):
        await run_tool("get_store_menu", build_context(transport), {"store_ref": "s7"})
    assert transport.calls == []


# get_product_options only shows the mandatory option groups.
async def test_get_product_options_shows_only_mandatory_groups() -> None:
    context = build_context(FakeMcpTransport())
    product_ref = context.catalog_refs.add_product("p-1004", PICANTE_STORE_ID, STORE_TYPE, 8000)
    result = await run_tool("get_product_options", context, {"product_ref": product_ref})
    assert "Tamaño" in result.summary
    assert "Extras" not in result.summary


# update_cart creates the cart with real ids and typed args, then reports the real total.
async def test_update_cart_creates_cart_and_reports_total() -> None:
    transport = FakeMcpTransport()
    context = build_context(transport, budget=50000)
    product_ref = context.catalog_refs.add_product("p-1001", PICANTE_STORE_ID, STORE_TYPE, 28000)
    result = await run_tool(
        "update_cart", context, {"items": [{"product_ref": product_ref, "units": 2}]}
    )
    created = transport.calls_to("create_shopping_cart")[0]
    assert created["store_id"] == PICANTE_STORE_ID
    assert created["address_id"] == HOME_ADDRESS_ID
    assert created["store_type"] == STORE_TYPE
    assert created["products"][0]["id"] == "p-1001" and created["products"][0]["units"] == 2
    assert len(transport.calls_to("view_cart")) == 1
    assert result.data["total"] == 45900
    assert result.data["fits_budget"] is True


# Products from two stores cannot share a cart.
async def test_update_cart_rejects_mixed_stores() -> None:
    from api.ordering.tools import InvalidRefError

    transport = FakeMcpTransport()
    context = build_context(transport)
    first = context.catalog_refs.add_product("p-1001", PICANTE_STORE_ID, STORE_TYPE, 28000)
    second = context.catalog_refs.add_product("p-2001", 900002, STORE_TYPE, 35000)
    with pytest.raises(InvalidRefError):
        await run_tool(
            "update_cart",
            context,
            {"items": [{"product_ref": first, "units": 1}, {"product_ref": second, "units": 1}]},
        )
    assert transport.calls_to("create_shopping_cart") == []


# view_cart reports total, delivery fee and minimum.
async def test_view_cart_reports_total_and_fee() -> None:
    result = await run_tool("view_cart", build_context(FakeMcpTransport()))
    assert result.data["total"] == 45900
    assert result.data["delivery_fee"] == 5000


# Without history, "the usual" invents nothing and offers to recommend instead.
async def test_reorder_usual_without_history_offers_recommendation() -> None:
    transport = FakeMcpTransport({"get_order_history": ORDER_HISTORY_EMPTY})
    result = await run_tool("reorder_usual", build_context(transport))
    assert result.data["usual"] is None
    assert "recomend" in result.summary.lower()
    assert transport.calls_to("create_shopping_cart") == []


# save_preference stores the food, through add_user_preference.
async def test_save_preference_calls_add_user_preference() -> None:
    transport = FakeMcpTransport()
    await run_tool(
        "save_preference", build_context(transport), {"key": "allergies", "value": "maní"}
    )
    sent = transport.calls_to("add_user_preference")[0]
    assert "maní" in str(sent)


# request_order_confirmation only proposes: it never charges.
async def test_request_order_confirmation_proposes_without_charging() -> None:
    transport = FakeMcpTransport()
    context = build_context(transport)
    result = await run_tool("request_order_confirmation", context)
    assert len(context.confirmation.proposals) == 1
    proposal = context.confirmation.proposals[0]
    assert proposal["store_type"] == STORE_TYPE and proposal["address_id"] == HOME_ADDRESS_ID
    assert transport.calls_to("place_order") == []
    assert result.data["outcome"] == "PENDING"


# No summary ever carries tokens, phone numbers or the Rappi user id.
async def test_summaries_never_carry_secrets() -> None:
    context = build_context(FakeMcpTransport())
    product_ref = context.catalog_refs.add_product("p-1001", PICANTE_STORE_ID, STORE_TYPE, 28000)
    results = [
        await run_tool("find_food", context, {"query": "picante"}),
        await run_tool("view_cart", context),
        await run_tool(
            "update_cart", context, {"items": [{"product_ref": product_ref, "units": 1}]}
        ),
        await run_tool("reorder_usual", context),
    ]
    for result in results:
        for secret in (FAKE_ACCESS_TOKEN, FAKE_WA_ID, str(FAKE_RAPPI_USER_ID)):
            assert secret not in result.summary
