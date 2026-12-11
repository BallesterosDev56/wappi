from __future__ import annotations

import uuid
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError

from api.agent_graph import GraphDeps, build_agent_graph
from api.agent_graph.prompts import build_system_prompt
from api.ordering.mcp_gateway import McpGateway
from api.ordering.tools.profile_tools import PreferenceArgs, save_preference
from tests.unit.recommender.fakes import (
    PICANTE_STORE_ID,
    FakeIntents,
    IsolatedMcpTransport,
    ScriptedToolChatModel,
    make_tool_context,
    product_fixture,
    store_fixture,
    tool_call,
)

pytestmark = pytest.mark.anyio


class CapturingScriptedChatModel(ScriptedToolChatModel):
    seen_system_prompts: list[str] = []

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        object.__setattr__(self, "seen_system_prompts", [])

    async def ainvoke(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
        if isinstance(input, list) and input:
            self.seen_system_prompts.append(str(input[0].content))
        return await super().ainvoke(input, config=config, **kwargs)


def test_preference_args_validates_mcp_categories_and_length() -> None:
    parsed = PreferenceArgs(key="taste", value="  picante  ")
    assert parsed.value == "picante"

    with pytest.raises(ValidationError):
        PreferenceArgs(key="unknown_key", value="picante")  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        PreferenceArgs(key="taste", value="   ")

    with pytest.raises(ValidationError):
        PreferenceArgs(key="others", value="x" * 201)


async def test_save_preference_reports_mcp_error_honestly() -> None:
    transport = IsolatedMcpTransport(
        {"add_user_preference": {"status": "error", "message": "failed"}}
    )
    ctx = make_tool_context(transport)
    result = await save_preference(ctx, PreferenceArgs(key="taste", value="dulce"))
    assert result.data["status"] == "error"
    assert result.data["saved"] is None
    assert "no se pudo guardar" in result.summary.lower()


def test_build_system_prompt_exposes_frequent_habits_without_hardcoded_rules() -> None:
    user_context = {
        "taste": ["picante"],
        "allergies": [],
        "profile": {
            "constraints": {"allergies": [], "dietetic_restrictions": []},
            "usual_items": [
                {
                    "store_id": PICANTE_STORE_ID,
                    "product_id": "p-1",
                    "name": "Alitas BBQ",
                    "count": 4,
                }
            ],
        },
    }
    prompt = build_system_prompt(user_context, {}, None)
    assert "Alitas BBQ (4x)" in prompt
    assert "Pedidos frecuentes" in prompt


async def test_graph_saves_multiple_preferences_and_updates_live_context() -> None:
    transport = IsolatedMcpTransport(
        {
            "search_stores_products_available": {
                "status": "success",
                "match": True,
                "stores": [
                    store_fixture(
                        PICANTE_STORE_ID,
                        "Mariscos y Más",
                        [
                            product_fixture("p-1", "Arroz con camarones", 32000, "Camarón fresco"),
                            product_fixture("p-2", "Salmón grill", 36000, "Con vegetales"),
                        ],
                    )
                ],
            }
        }
    )
    model = CapturingScriptedChatModel(
        messages=iter(
            [
                AIMessage(content="Veo que pides bastante alitas, ¿quieres guardar ese gusto?"),
                tool_call("save_preference", {"key": "taste", "value": "salmón"}, "c1"),
                tool_call("save_preference", {"key": "allergies", "value": "camarón"}, "c2"),
                tool_call(
                    "save_preference",
                    {"key": "dietetic_restrictions", "value": "sin lactosa"},
                    "c3",
                ),
                tool_call("find_food", {"query": "mariscos"}, "c4"),
                AIMessage(content="Listo, guardé tus preferencias y filtré camarones."),
            ]
        )
    )

    async def align_picks(candidates: list, mood: str | None, budget: int | None) -> list[dict]:
        return [{"ref": c.ref, "reason": "seguro"} for c in candidates[:2]]

    async def map_mood(mood: str, names: list[str]) -> list[str]:
        return names[:1]

    async def label_confirmation(text: str) -> str:
        return "CONFIRM"

    deps = GraphDeps(
        chat_model=model,
        intents=FakeIntents(),
        label_confirmation=label_confirmation,
        align_picks=align_picks,
        map_mood=map_mood,
    )
    graph = build_agent_graph(deps, checkpointer=InMemorySaver())
    user_id = uuid.uuid4()
    config = {
        "configurable": {
            "thread_id": str(user_id),
            "user_id": user_id,
            "gateway": McpGateway(transport=transport, writes_enabled=True),
            "confirmation": None,
        }
    }

    async for _ in graph.astream(
        {"messages": [HumanMessage(content="hola")]}, config=config, stream_mode="updates"
    ):
        pass
    assert "Alitas picantes x8 (2x)" in model.seen_system_prompts[0]

    async for _ in graph.astream(
        {
            "messages": [
                HumanMessage(
                    content="sí, guarda salmón, alergia a camarón y sin lactosa, y búscame algo"
                )
            ]
        },
        config=config,
        stream_mode="updates",
    ):
        pass

    state = (await graph.aget_state(config)).values
    assert len(transport.calls_to("add_user_preference")) == 3
    assert "camarón" in state["user_context"]["allergies"]
    assert "salmón" in state["user_context"]["taste"]
    assert (
        "sin lactosa"
        in state["user_context"]["profile"]["constraints"]["dietetic_restrictions"]
    )
    cards = [p for p in state["outbound"] if type(p).__name__ == "OptionCard"]
    assert [card.product_name for card in cards] == ["Salmón grill"]


async def test_save_preference_blocked_when_mcp_writes_disabled() -> None:
    transport = IsolatedMcpTransport()
    model = CapturingScriptedChatModel(
        messages=iter(
            [
                tool_call("save_preference", {"key": "taste", "value": "dulce"}, "c1"),
                AIMessage(content="No tengo permisos para guardar cambios ahora."),
            ]
        )
    )

    async def noop(*args: Any) -> list:
        return []

    async def label(text: str) -> str:
        return "CONFIRM"

    deps = GraphDeps(
        chat_model=model,
        intents=FakeIntents(),
        label_confirmation=label,
        align_picks=noop,
        map_mood=noop,
    )
    graph = build_agent_graph(deps, checkpointer=InMemorySaver())
    user_id = uuid.uuid4()
    config = {
        "configurable": {
            "thread_id": str(user_id),
            "user_id": user_id,
            "gateway": McpGateway(transport=transport, writes_enabled=False),
            "confirmation": None,
        }
    }
    async for _ in graph.astream(
        {"messages": [HumanMessage(content="guarda dulce")]},
        config=config,
        stream_mode="updates",
    ):
        pass

    state = (await graph.aget_state(config)).values
    assert transport.calls_to("add_user_preference") == []
    assert "dulce" not in state["user_context"]["taste"]
