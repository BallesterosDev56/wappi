import unicodedata
from dataclasses import dataclass
from typing import Any

# --- CONSTANTS ----------------------------------------------------------------

REF_PREFIX = "p"


# --- MODELS -------------------------------------------------------------------


# One orderable product with the store data the cards need; everything comes from the MCP.
@dataclass(frozen=True)
class Candidate:
    ref: str
    product_id: str
    store_id: int
    store_name: str
    store_type: str
    name: str
    description: str
    price: int
    eta: str | None
    rating: float | None
    total_reviews: int
    image_url: str | None


# --- HELPERS ------------------------------------------------------------------


# Lowercases and strips accents so 'Maní' and 'MANI' compare equal.
def normalize_text(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.lower())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


# True when the product name or description mentions any declared allergen.
def mentions_allergen(product: dict[str, Any], normalized_allergies: list[str]) -> bool:
    text = normalize_text(f"{product.get('name') or ''} {product.get('description') or ''}")
    return any(allergen in text for allergen in normalized_allergies)


# True when the product passes the hard filters: in stock, in budget, allergen free.
def is_eligible(
    product: dict[str, Any], normalized_allergies: list[str], budget: int | None
) -> bool:
    if not product.get("in_stock"):
        return False
    if budget is not None and product["price"] > budget:
        return False
    return not mentions_allergen(product, normalized_allergies)


# --- BUILDER ------------------------------------------------------------------


# Flattens a product search answer into filtered candidates with short refs (p1, p2...).
def build_candidates(
    search_result: dict[str, Any], allergies: list[str], budget: int | None
) -> list[Candidate]:
    normalized_allergies = [normalize_text(a).strip() for a in allergies if a.strip()]
    candidates: list[Candidate] = []
    for store in search_result.get("stores") or []:
        # 1. Closed stores can't deliver now, so none of their products are offered.
        if not store.get("delivery_now"):
            continue
        for product in store.get("products") or []:
            # 2. Hard filters run in code so the LLM can never bring back an allergen.
            if not is_eligible(product, normalized_allergies, budget):
                continue
            candidates.append(
                Candidate(
                    ref=f"{REF_PREFIX}{len(candidates) + 1}",
                    product_id=str(product["id"]),
                    store_id=store["store_id"],
                    store_name=store.get("store_name", ""),
                    store_type=store.get("store_type", ""),
                    name=product.get("name", ""),
                    description=product.get("description") or "",
                    price=product["price"],
                    eta=store.get("eta"),
                    rating=store.get("store_rating_score"),
                    total_reviews=store.get("total_reviews") or 0,
                    image_url=product.get("image"),
                )
            )
    return candidates
