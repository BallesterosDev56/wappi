from __future__ import annotations

import uuid
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from api.agent_graph import GraphDeps, build_agent_graph
from api.channels.whatsapp.renderer import MAX_CARDS, MAX_MESSAGES, render_outbound
from api.core.outbound_message import OptionCard, OutboundMessage
from api.ordering.tools import LLM_TOOLS
from api.ordering.tools.catalog_tools import FindFoodArgs, StoreMenuArgs, find_food, get_store_menu
from tests.unit.recommender.fakes import (
    HOME_ADDRESS_ID,
    PICANTE_STORE_ID,
    FakeConfirmation,
    IsolatedMcpTransport,
    ScriptedToolChatModel,
    make_tool_context,
    product_fixture,
    store_fixture,
    tool_call,
)

pytestmark = pytest.mark.anyio


async def _run_graph_turn(
    graph: Any, text: str, config: dict[str, Any]
) -> tuple[list[str], dict[str, Any]]:
    visited: list[str] = []
    async for update in graph.astream(
        {"messages": [HumanMessage(content=text)]}, config=config, stream_mode="updates"
    ):
        visited.extend(update.keys())
    state = await graph.aget_state(config)
    return visited, state.values


def _build_app_graph(
    messages: list[AIMessage],
    *,
    align_picks: Any | None = None,
    map_mood: Any | None = None,
) -> Any:
    from api.ordering.mcp_gateway import McpGateway  # noqa: F401
    from tests.unit.recommender.fakes import FakeIntents

    async def default_align(candidates: list, mood: str | None, budget: int | None) -> list[dict]:
        return [{"ref": c.ref, "reason": "alineado con tu gusto"} for c in candidates[:3]]

    async def default_map_mood(mood: str, names: list[str]) -> list[str]:
        return names[:1]

    async def label_confirmation(text: str) -> str:
        return "CONFIRM"

    deps = GraphDeps(
        chat_model=ScriptedToolChatModel(messages=iter(messages)),
        intents=FakeIntents(),
        label_confirmation=label_confirmation,
        align_picks=align_picks or default_align,
        map_mood=map_mood or default_map_mood,
    )
    return build_agent_graph(deps, checkpointer=InMemorySaver())


async def test_app_normal_flow_find_food_to_whatsapp_cards_and_confirmation() -> None:
    from api.ordering.mcp_gateway import McpGateway

    transport = IsolatedMcpTransport()
    confirmation = FakeConfirmation()
    user_id = uuid.uuid4()
    graph = _build_app_graph(
        [
            tool_call("find_food", {"query": "picante"}, "c1"),
            AIMessage(content="Aquí tienes tres opciones seguras para ti."),
            tool_call("reorder_usual", {}, "c2"),
            tool_call("update_cart", {"items": [{"product_ref": "p4", "units": 1}]}, "c3"),
            tool_call("request_order_confirmation", {}, "c4"),
        ]
    )
    config = {
        "configurable": {
            "thread_id": str(user_id),
            "user_id": user_id,
            "gateway": McpGateway(transport=transport, writes_enabled=True),
            "confirmation": confirmation,
        }
    }

    visited_1, state_1 = await _run_graph_turn(graph, "quiero algo picante", config)
    assert "load_context" in visited_1 and "agent" in visited_1
    cards = [part for part in state_1["outbound"] if isinstance(part, OptionCard)]
    assert len(cards) == 3
    assert all("maní" not in card.product_name.lower() for card in cards)
    rendered = render_outbound(
        OutboundMessage(parts=state_1["outbound"]), wa_id="573001112233", card_images_enabled=True
    )
    assert len(rendered) <= MAX_MESSAGES
    assert sum(1 for msg in rendered if msg["type"] != "text") <= MAX_CARDS

    visited_2, state_2 = await _run_graph_turn(graph, "pide lo de siempre", config)
    assert "present_summary" in visited_2
    assert len(confirmation.proposals) == 1
    assert confirmation.proposals[0]["address_id"] == HOME_ADDRESS_ID
    created_carts = transport.calls_to("create_shopping_cart")
    assert len(created_carts) == 1
    assert created_carts[0]["store_id"] == PICANTE_STORE_ID
    assert created_carts[0]["products"] == [{"id": "p-1001", "units": 1}]
    assert any(type(part).__name__ == "OrderSummary" for part in state_2["outbound"])


async def test_app_find_food_empty_search_explains_reason_without_crashing() -> None:
    transport = IsolatedMcpTransport(
        {
            "search_stores_products_available": {
                "status": "success",
                "match": False,
                "stores": [],
            }
        }
    )
    ctx = make_tool_context(transport)
    result = await find_food(ctx, FindFoodArgs(query="sushi vegano"))
    assert result.data["options"] == []
    assert result.data["empty_reason"] == "no_results"
    assert "<datos_tienda>" in result.summary


async def test_app_find_food_all_filtered_out_reports_filtered_reason() -> None:
    transport = IsolatedMcpTransport(
        {
            "search_stores_products_available": {
                "status": "success",
                "match": True,
                "stores": [
                    store_fixture(
                        PICANTE_STORE_ID,
                        "Picante House",
                        [product_fixture("p-1", "Bowl de maní", 60000, "Con maní")],
                    )
                ],
            }
        }
    )
    ctx = make_tool_context(transport, allergies=["maní"], budget=40000)
    result = await find_food(ctx, FindFoodArgs(query="bowl"))
    assert result.data["options"] == []
    assert result.data["empty_reason"] == "filtered_out"


async def test_app_menu_cache_reuses_within_transport_and_isolates_across_transports() -> None:
    t1 = IsolatedMcpTransport(
        {
            "get_restaurant_store_products": {
                "products": [product_fixture("p-10", "Taco A", 15000)]
            }
        }
    )
    t2 = IsolatedMcpTransport(
        {
            "get_restaurant_store_products": {
                "products": [product_fixture("p-20", "Taco B", 18000)]
            }
        }
    )
    ctx1 = make_tool_context(t1)
    ref1 = ctx1.catalog_refs.add_store(PICANTE_STORE_ID, "restaurant")
    first = await get_store_menu(ctx1, StoreMenuArgs(store_ref=ref1))
    second = await get_store_menu(ctx1, StoreMenuArgs(store_ref=ref1))
    assert len(t1.calls_to("get_restaurant_store_products")) == 1
    assert first.data["options"][0]["name"] == second.data["options"][0]["name"] == "Taco A"

    ctx2 = make_tool_context(t2)
    ref2 = ctx2.catalog_refs.add_store(PICANTE_STORE_ID, "restaurant")
    other = await get_store_menu(ctx2, StoreMenuArgs(store_ref=ref2))
    assert len(t2.calls_to("get_restaurant_store_products")) == 1
    assert other.data["options"][0]["name"] == "Taco B"


async def test_app_tool_registry_runs_all_recommendation_tools_cleanly() -> None:
    transport = IsolatedMcpTransport()
    ctx = make_tool_context(transport)
    found = await LLM_TOOLS["find_food"].run(ctx, FindFoodArgs(query="picante"))
    assert found.data["options"]
    usual = await LLM_TOOLS["reorder_usual"].run(ctx, LLM_TOOLS["reorder_usual"].args_schema())
    assert usual.data["usual"] is not None
    assert usual.data["usual"]["price"] == 29500
