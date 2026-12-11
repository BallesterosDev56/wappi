from __future__ import annotations

from types import SimpleNamespace

import pytest

import api.main as main_module
from api.channels.whatsapp.renderer import render_outbound
from api.core.outbound_message import Link, OptionCard, OutboundMessage, Text
from api.core.settings import Settings
from api.ordering.recommender.candidates import Candidate
from api.ordering.recommender.validation import validate_picks
from api.ordering.tools.catalog_tools import FindFoodArgs, find_food
from tests.unit.recommender.fakes import (
    PICANTE_STORE_ID,
    SUSHI_STORE_ID,
    IsolatedMcpTransport,
    make_tool_context,
    product_fixture,
    store_fixture,
)

# --- CONSTANTS ----------------------------------------------------------------

WA_ID = "573000000000"
SEARCH_TEXT = "plato buscado"
MATCH_REASON = "es justo lo que pediste"

pytestmark = pytest.mark.anyio


# --- HELPERS ------------------------------------------------------------------


# A search answer where one store sells the searched dish next to unrelated products.
def mixed_search_answer() -> dict:
    return {
        "status": "success",
        "match": "exact",
        "unmatched_terms": [],
        "stores": [
            store_fixture(
                PICANTE_STORE_ID,
                "Tienda Uno",
                [
                    product_fixture("p-1001", "Producto sin relación", 12000),
                    product_fixture("p-1002", "Plato buscado de la casa", 25000),
                ],
            ),
            store_fixture(
                SUSHI_STORE_ID,
                "Tienda Dos",
                [product_fixture("p-2001", "Otro producto", 9000)],
                rating=4.9,
                total_reviews=900,
            ),
        ],
    }


# Minimal card so renderer tests can tell cards apart by ref.
def card(ref: str) -> OptionCard:
    return OptionCard(
        ref=ref,
        image_url=f"https://images.rappi.com/products/{ref}.png",
        store_name="Tienda",
        product_name=ref,
        price=10000,
        currency="COP",
        eta="20 min",
        rating=4.5,
        reason=None,
    )


# Short label of each rendered message: the card's image link or the text body.
def message_labels(parts: list) -> list[str]:
    messages = render_outbound(OutboundMessage(parts=parts), wa_id=WA_ID, card_images_enabled=True)
    return [m["image"]["link"] if m["type"] == "image" else m["text"]["body"] for m in messages]


# --- TESTS --------------------------------------------------------------------


# Rating fill-ins are flagged, so nobody can present them as what the user asked for.
def test_validate_picks_flags_rating_fill_ins() -> None:
    candidates = [
        Candidate(f"p{i}", str(i), 1, "S", "restaurant", f"N{i}", "", 100, None, 4.5, 10, None)
        for i in range(1, 4)
    ]
    validated = validate_picks([{"ref": "p2", "reason": "sí"}], candidates)
    assert [(v.candidate.ref, v.aligned) for v in validated] == [
        ("p2", True),
        ("p1", False),
        ("p3", False),
    ]


# The aligner hears the search text, and the agent's summary keeps matches apart from filler.
async def test_find_food_sends_search_text_to_aligner_and_marks_filler() -> None:
    transport = IsolatedMcpTransport({"search_stores_products_available": mixed_search_answer()})
    seen_requests: list[str | None] = []

    async def align_only_the_match(candidates: list, mood: str | None, budget: int | None):
        seen_requests.append(mood)
        return [{"ref": c.ref, "reason": MATCH_REASON} for c in candidates if "buscado" in c.name]

    ctx = make_tool_context(transport, align_picks=align_only_the_match)
    result = await find_food(ctx, FindFoodArgs(query=SEARCH_TEXT))

    assert seen_requests[0].startswith(f"busca: {SEARCH_TEXT}")
    options = result.data["options"]
    assert options[0]["name"] == "Plato buscado de la casa"
    assert [o["matches_request"] for o in options] == [True, False, False]
    matches, filler = result.summary.split("no verificadas como lo pedido")
    assert f"Búsqueda: {SEARCH_TEXT}" in matches
    assert "Plato buscado de la casa" in matches and MATCH_REASON in matches
    assert "Producto sin relación" in filler and "Otro producto" in filler


# When the aligner finds nothing that fits, the summary says so instead of passing filler off.
async def test_find_food_summary_says_when_nothing_matches() -> None:
    transport = IsolatedMcpTransport({"search_stores_products_available": mixed_search_answer()})

    async def align_nothing(candidates: list, mood: str | None, budget: int | None):
        return []

    ctx = make_tool_context(transport, align_picks=align_nothing)
    result = await find_food(ctx, FindFoodArgs(query=SEARCH_TEXT))

    assert "Coinciden con lo pedido: ninguna" in result.summary
    assert not any(o["matches_request"] for o in result.data["options"])


# A reply text written after the cards is sent before them, so slow images can't split it.
def test_renderer_sends_trailing_text_before_cards() -> None:
    labels = message_labels([card("a"), card("b"), Text(body="¿Cuál quieres?")])
    assert labels[0] == "¿Cuál quieres?"
    assert [label.rsplit("/", 1)[-1] for label in labels[1:]] == ["a.png", "b.png"]


# Non-text parts keep their place, so links and summaries never jump ahead of the cards.
def test_renderer_keeps_links_after_cards() -> None:
    labels = message_labels([card("a"), Link(label="Abrir", url="https://rappi.com/x")])
    assert labels[0].endswith("a.png")
    assert labels[1] == "Abrir: https://rappi.com/x"


# The real aligner prompt carries the search text and asks for Spanish reasons with no filler.
def test_align_prompt_carries_request_and_spanish_rules(monkeypatch) -> None:
    prompts: list[str] = []

    class _Structured:
        async def ainvoke(self, prompt: str):
            prompts.append(prompt)
            return {"picks": []}

    class _ModelFactory:
        def __init__(self, **_kwargs):
            pass

        def with_structured_output(self, _schema):
            return _Structured()

        async def ainvoke(self, _prompt):
            return SimpleNamespace(content="CONFIRM")

    monkeypatch.setattr(main_module, "ChatGroq", _ModelFactory)
    monkeypatch.setattr(main_module, "ChatOpenAI", _ModelFactory)
    settings = Settings(
        _env_file=None,
        OPENAI_API_KEY="openai",
        GROQ_API_KEY="groq",
        LLM_AGENT_MODEL="agent",
        LLM_MOOD_MODEL="mood",
        LLM_ALIGN_MODEL="align",
        LLM_CONFIRM_MODEL="confirm",
    )
    deps = main_module.build_graph_deps(settings, None)
    candidate = Candidate("p1", "1", 1, "S", "restaurant", "N", "", 100, None, 4.5, 10, None)

    import asyncio

    asyncio.run(deps.align_picks([candidate], f"busca: {SEARCH_TEXT}", 50000))

    assert f"busca: {SEARCH_TEXT}" in prompts[0]
    assert "español" in prompts[0] and "no los elijas para completar" in prompts[0]
