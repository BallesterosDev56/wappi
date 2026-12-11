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


# Expands a normalized allergen term with simple Spanish singular/plural variants.
def _allergen_variants(term: str) -> tuple[str, ...]:
    variants = [term]
    if term.endswith("ces") and len(term) > 3:
        variants.append(term[:-3] + "z")
    elif term.endswith("es") and len(term) > 3:
        variants.append(term[:-2])
    elif term.endswith("s") and len(term) > 2:
        variants.append(term[:-1])
    elif term.endswith("z") and len(term) > 2:
        variants.append(term[:-1] + "ces")
    else:
        variants.append(f"{term}s")
        variants.append(f"{term}es")
    return tuple(dict.fromkeys(variants))


# True when the product name or description mentions any declared allergen.
def mentions_allergen(product: dict[str, Any], normalized_allergies: list[str]) -> bool:
    if not normalized_allergies:
        return False
    # 1. Menu items name the dish in 'title', search results in 'name', so both are checked.
    name = product.get("name") or product.get("title") or ""
    text = normalize_text(f"{name} {product.get('description') or ''}")
    return any(
        variant in text
        for allergen in normalized_allergies
        for variant in _allergen_variants(allergen)
    )


# True when product fields are valid and pass stock, budget, and allergen filters.
def is_eligible(
    product: dict[str, Any], normalized_allergies: list[str], budget: int | None
) -> bool:
    if not product.get("id") or not product.get("in_stock"):
        return False
    price = product.get("price")
    if not isinstance(price, int) or isinstance(price, bool) or price < 0:
        return False
    if budget is not None and price > budget:
        return False
    return not mentions_allergen(product, normalized_allergies)


# --- BUILDER ------------------------------------------------------------------


# Flattens a product search answer into filtered candidates with short refs (p1, p2...).
def build_candidates(
    search_result: dict[str, Any], allergies: list[str], budget: int | None
) -> list[Candidate]:
    normalized_allergies = [normalize_text(a).strip() for a in allergies if a.strip()]
    candidates: list[Candidate] = []
    seen_keys: set[tuple[Any, str]] = set()
    for store in search_result.get("stores") or []:
        # 1. Closed stores can't deliver now, so none of their products are offered.
        if not store.get("delivery_now") or store.get("store_id") is None:
            continue
        store_id = store["store_id"]
        for product in store.get("products") or []:
            # 2. Hard filters run in code so the LLM can never bring back an allergen.
            if not is_eligible(product, normalized_allergies, budget):
                continue
            product_id = str(product["id"])
            key = (store_id, product_id)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            candidates.append(
                Candidate(
                    ref=f"{REF_PREFIX}{len(candidates) + 1}",
                    product_id=product_id,
                    store_id=store_id,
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
