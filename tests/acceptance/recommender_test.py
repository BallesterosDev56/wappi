import copy

from tests.acceptance.fakes import (
    FAVORITES_FOUND,
    FAVORITES_NOT_FOUND,
    ORDER_HISTORY_EMPTY,
    ORDER_HISTORY_WITH_ORDERS,
    PICANTE_STORE_ID,
    PREFERENCES_EMPTY,
    PREFERENCES_PEANUT_ALLERGY,
    SEARCH_RESPONSE,
    STORE_MENU_RESPONSE,
    SUSHI_STORE_ID,
    build_product,
)

# --- CONSTANTS ----------------------------------------------------------------

PEANUT_PRODUCT_ID = "p-1002"
OUT_OF_STOCK_PRODUCT_ID = "p-3003"
CLOSED_STORE_PRODUCT_ID = "p-4001"
EXPENSIVE_PRODUCT_ID = "p-3002"
MIN_PICKS = 3


# --- HELPERS ------------------------------------------------------------------


# Product ids of a candidate list, for compact assertions.
def product_ids(candidates: list) -> set[str]:
    return {candidate.product_id for candidate in candidates}


# The short ref the builder gave to a real product id.
def ref_for(candidates: list, product_id: str) -> str:
    return next(c.ref for c in candidates if c.product_id == product_id)


# --- TESTS: CANDIDATES --------------------------------------------------------


# Candidates get short refs (p1, p2...) and keep store, price, ETA and rating from the MCP.
def test_candidates_get_short_refs_and_mcp_data() -> None:
    from api.ordering.recommender import build_candidates

    candidates = build_candidates(SEARCH_RESPONSE, allergies=[], budget=None)
    assert [c.ref for c in candidates] == [f"p{i}" for i in range(1, len(candidates) + 1)]
    alitas = next(c for c in candidates if c.product_id == "p-1001")
    assert (alitas.store_id, alitas.price, alitas.rating, alitas.total_reviews) == (
        PICANTE_STORE_ID,
        28000,
        4.7,
        1798,
    )


# Closed stores and out-of-stock products are never candidates.
def test_candidates_drop_closed_stores_and_out_of_stock() -> None:
    from api.ordering.recommender import build_candidates

    ids = product_ids(build_candidates(SEARCH_RESPONSE, allergies=[], budget=None))
    assert CLOSED_STORE_PRODUCT_ID not in ids
    assert OUT_OF_STOCK_PRODUCT_ID not in ids


# Products above the budget are dropped.
def test_candidates_respect_budget() -> None:
    from api.ordering.recommender import build_candidates

    candidates = build_candidates(SEARCH_RESPONSE, allergies=[], budget=40000)
    assert EXPENSIVE_PRODUCT_ID not in product_ids(candidates)
    assert all(candidate.price <= 40000 for candidate in candidates)


# A declared allergen in name or description removes the product, ignoring case and accents.
def test_candidates_never_contain_declared_allergens() -> None:
    from api.ordering.recommender import build_candidates

    search = copy.deepcopy(SEARCH_RESPONSE)
    search["stores"][1]["products"].append(
        build_product("p-2003", "Ensalada MANI crocante", 22000, "Con aderezo")
    )
    for allergy in ("maní", "mani", "Maní"):
        candidates = build_candidates(search, allergies=[allergy], budget=None)
        texts = [f"{c.name} {c.description}".lower() for c in candidates]
        assert PEANUT_PRODUCT_ID not in product_ids(candidates)
        assert "p-2003" not in product_ids(candidates)
        assert not any("maní" in text or "mani" in text for text in texts)


# --- TESTS: VALIDATION --------------------------------------------------------


# Invented refs are dropped, prices come from the MCP and the list is filled to 3.
def test_validator_drops_invented_refs_and_fills_by_weighted_rating() -> None:
    from api.ordering.recommender import build_candidates, validate_picks

    candidates = build_candidates(SEARCH_RESPONSE, allergies=[], budget=None)
    sushi_ref = ref_for(candidates, "p-2001")
    picks = [
        {"ref": "p99", "reason": "inventado"},
        {"ref": "s1", "reason": "no es un producto"},
        {"ref": sushi_ref, "reason": "te gusta el picante", "price": 1},
    ]
    validated = validate_picks(picks, candidates, min_picks=MIN_PICKS)
    assert len(validated) == MIN_PICKS
    assert validated[0].candidate.product_id == "p-2001"
    assert validated[0].candidate.price == 35000
    assert validated[0].reason == "te gusta el picante"
    filled_stores = {pick.candidate.store_id for pick in validated[1:]}
    assert filled_stores == {PICANTE_STORE_ID}


# A 4.9 store with 12 reviews ranks below a 4.4 store with 320 when filling.
def test_weighted_rating_prefers_many_reviews_over_few() -> None:
    from api.ordering.recommender import build_candidates, validate_picks

    search = copy.deepcopy(SEARCH_RESPONSE)
    del search["stores"][0]
    candidates = build_candidates(search, allergies=[], budget=None)
    validated = validate_picks([], candidates, min_picks=2)
    assert {pick.candidate.store_id for pick in validated} == {SUSHI_STORE_ID}


# The same ref twice only counts once.
def test_validator_drops_duplicate_refs() -> None:
    from api.ordering.recommender import build_candidates, validate_picks

    candidates = build_candidates(SEARCH_RESPONSE, allergies=[], budget=None)
    ref = ref_for(candidates, "p-1003")
    validated = validate_picks(
        [{"ref": ref, "reason": "a"}, {"ref": ref, "reason": "b"}], candidates, min_picks=MIN_PICKS
    )
    assert [pick.candidate.product_id for pick in validated].count("p-1003") == 1
    assert len(validated) == MIN_PICKS


# --- TESTS: USUAL ORDER AND PROFILE -------------------------------------------


# Without order history there is no usual order: nothing is invented.
def test_usual_order_without_history_is_none() -> None:
    from api.ordering.recommender import compute_usual_order

    assert compute_usual_order(ORDER_HISTORY_EMPTY, {}) is None


# The most frequent recent item wins and its price is revalidated against the live menu.
def test_usual_order_uses_frequency_and_live_menu_price() -> None:
    from api.ordering.recommender import compute_usual_order

    usual = compute_usual_order(ORDER_HISTORY_WITH_ORDERS, {PICANTE_STORE_ID: STORE_MENU_RESPONSE})
    assert usual is not None
    assert (usual.store_id, usual.product_id, usual.price) == (PICANTE_STORE_ID, "p-1001", 28000)


# If the usual item is no longer on the menu, there is no usual order.
def test_usual_order_is_none_when_item_left_the_menu() -> None:
    from api.ordering.recommender import compute_usual_order

    menu = copy.deepcopy(STORE_MENU_RESPONSE)
    menu["products"] = [p for p in menu["products"] if p["id"] != "p-1001"]
    assert compute_usual_order(ORDER_HISTORY_WITH_ORDERS, {PICANTE_STORE_ID: menu}) is None


# An empty account gives a cold-start profile in the SPEC's shape.
def test_taste_profile_cold_start() -> None:
    from api.ordering.profile.taste_profile import build_taste_profile

    profile = build_taste_profile(PREFERENCES_EMPTY, ORDER_HISTORY_EMPTY, FAVORITES_NOT_FOUND)
    assert profile["cold_start"] is True
    assert profile["constraints"] == {"allergies": [], "dietetic_restrictions": []}
    assert profile["usual_items"] == []


# Allergies come from Rappi preferences and history fills usual items and favorite stores.
def test_taste_profile_from_preferences_and_history() -> None:
    from api.ordering.profile.taste_profile import build_taste_profile

    profile = build_taste_profile(
        PREFERENCES_PEANUT_ALLERGY, ORDER_HISTORY_WITH_ORDERS, FAVORITES_FOUND
    )
    assert profile["cold_start"] is False
    assert profile["constraints"]["allergies"] == ["maní"]
    top_item = profile["usual_items"][0]
    assert (top_item["store_id"], top_item["product_id"], top_item["count"]) == (
        PICANTE_STORE_ID,
        "p-1001",
        2,
    )
    assert profile["favorite_stores"][0]["store_id"] == PICANTE_STORE_ID
