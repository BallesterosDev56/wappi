from __future__ import annotations

import pytest

from api.agent_graph.prompts import build_system_prompt
from api.agent_graph.tool_adapter import RecordingConfirmation, build_tool_context
from api.ordering.profile.taste_profile import build_taste_profile
from api.ordering.recommender import (
    PersonalizationContext,
    build_candidates,
    personalization_score,
    validate_picks,
)
from api.ordering.tools.catalog_tools import FindFoodArgs, find_food
from api.ordering.tools.profile_tools import reorder_usual
from api.ordering.tools.registry import EmptyArgs
from tests.unit.recommender.fakes import (
    HOME_ADDRESS_ID,
    HOME_LAT,
    HOME_LNG,
    PICANTE_STORE_ID,
    SUSHI_STORE_ID,
    VEGGIE_STORE_ID,
    FakeConfirmation,
    IsolatedMcpTransport,
    make_tool_context,
    product_fixture,
    store_fixture,
)

pytestmark = pytest.mark.anyio


async def test_reorder_usual_uses_history_and_live_menu_with_short_refs() -> None:
    transport = IsolatedMcpTransport()
    ctx = make_tool_context(transport)
    result = await reorder_usual(ctx, EmptyArgs())

    usual = result.data["usual"]
    assert usual is not None
    assert usual["name"] == "Alitas picantes x8"
    assert usual["price"] == 29500
    assert usual["ref"] == "p1"
    assert usual["store_ref"] == "s1"
    assert ctx.catalog_refs.resolve_product("p1").product_id == "p-1001"
    assert "p-1001" not in result.summary
    assert str(PICANTE_STORE_ID) not in result.summary
    assert "<datos_tienda>" in result.summary


async def test_reorder_usual_blocks_allergen_or_over_budget_usual_item() -> None:
    transport = IsolatedMcpTransport(
        {
            "get_restaurant_store_products": {
                "products": [
                    product_fixture("p-1001", "Alitas picantes x8", 29500, "Salsa de maní")
                ]
            }
        }
    )
    allergen_ctx = make_tool_context(transport, allergies=["maní"])
    allergen_res = await reorder_usual(allergen_ctx, EmptyArgs())
    assert allergen_res.data["usual"] is None
    assert "alérgeno" in allergen_res.summary.lower()

    budget_transport = IsolatedMcpTransport()
    budget_ctx = make_tool_context(budget_transport, budget=25000)
    budget_res = await reorder_usual(budget_ctx, EmptyArgs())
    assert budget_res.data["usual"] is None
    assert "presupuesto" in budget_res.summary.lower()


async def test_find_food_falls_back_to_user_taste_when_no_query_or_mood() -> None:
    transport = IsolatedMcpTransport()
    seen_mood_queries: list[str] = []

    async def capture_map_mood(mood: str, names: list[str]) -> list[str]:
        seen_mood_queries.append(mood)
        return ["Mexicana"]

    ctx = make_tool_context(transport, taste=["mexicana", "picante"], map_mood=capture_map_mood)
    await find_food(ctx, FindFoodArgs())

    assert seen_mood_queries == ["mexicana picante"]
    assert len(transport.calls_to("get_stores_categories")) == 1
    assert transport.calls_to("search_stores_products_available")[0]["query"] == "Mexicana"


def test_personalization_score_boosts_taste_favorites_usual_and_group_orders() -> None:
    search = {
        "stores": [
            store_fixture(
                SUSHI_STORE_ID,
                "Sushi Neutro",
                [product_fixture("p-2001", "Roll clásico", 30000, "Salmón fresco")],
                rating=4.5,
                total_reviews=300,
            ),
            store_fixture(
                VEGGIE_STORE_ID,
                "Verde Vivo",
                [
                    product_fixture(
                        "p-3001",
                        "Combo tacos veganos para compartir",
                        44000,
                        "Ocho tacos picantes",
                    )
                ],
                rating=4.5,
                total_reviews=300,
            ),
        ]
    }
    candidates = build_candidates(search, allergies=[], budget=None)
    context = PersonalizationContext(
        taste=("picante",),
        dietetic_restrictions=("vegano",),
        favorite_store_ids=frozenset({VEGGIE_STORE_ID}),
        usual_product_keys=frozenset({(VEGGIE_STORE_ID, "p-3001")}),
        people=3,
    )
    validated = validate_picks([], candidates, min_picks=2, context=context)
    assert validated[0].candidate.product_id == "p-3001"
    assert personalization_score(validated[0].candidate, context) > personalization_score(
        validated[1].candidate, context
    )


def test_allergen_filter_handles_accents_and_spanish_plurals() -> None:
    search = {
        "stores": [
            store_fixture(
                PICANTE_STORE_ID,
                "Picante House",
                [
                    product_fixture("p-1", "Ensalada de nueces", 22000, "Con miel"),
                    product_fixture("p-2", "Arroz con camarones", 28000, "Salteado"),
                    product_fixture("p-3", "Tacos de pollo", 24000, "Limón y cilantro"),
                ],
            )
        ]
    }
    candidates = build_candidates(search, allergies=["nuez", "camarón"], budget=None)
    assert [c.product_id for c in candidates] == ["p-3"]


def test_tool_adapter_and_prompt_propagate_full_personalization_profile() -> None:
    transport = IsolatedMcpTransport()
    prefs = {
        "data": {
            "allergies": ["maní"],
            "dietetic_restrictions": ["sin cerdo"],
            "taste": ["picante"],
        }
    }
    history = {
        "data": {
            "orders": [
                {
                    "order_id": 1,
                    "store": {"store_id": PICANTE_STORE_ID, "name": "Picante House"},
                    "products": [{"id": "p-1001", "store_id": PICANTE_STORE_ID, "name": "Alitas"}],
                }
            ]
        }
    }
    favorites = {"stores": [{"store_id": PICANTE_STORE_ID, "store_name": "Picante House"}]}
    profile = build_taste_profile(prefs, history, favorites)
    state = {
        "session_slots": {"address_id": HOME_ADDRESS_ID, "budget": 45000, "people": 2},
        "user_context": {
            "allergies": profile["constraints"]["allergies"],
            "taste": profile["taste"],
            "profile": profile,
        },
        "catalog_refs": {},
    }
    deps = type(
        "Deps",
        (),
        {
            "align_picks": lambda *a: None,
            "map_mood": lambda *a: None,
        },
    )()
    ctx = build_tool_context(
        state,
        {"gateway": transport, "user_id": "u-1"},
        RecordingConfirmation(FakeConfirmation()),
        deps,
        (HOME_LAT, HOME_LNG),
    )
    assert ctx.allergies == ["maní"]
    assert ctx.taste == ["picante"]
    assert ctx.dietetic_restrictions == ["sin cerdo"]
    assert ctx.favorite_store_ids == [PICANTE_STORE_ID]
    assert ctx.usual_items[0]["product_id"] == "p-1001"

    prompt = build_system_prompt(state["user_context"], state["session_slots"], None)
    assert "Gustos: picante" in prompt
    assert "Alergias: maní" in prompt
    assert "Restricciones dietéticas: sin cerdo" in prompt
    assert "Personas: 2" in prompt
