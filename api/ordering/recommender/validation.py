from dataclasses import dataclass, field
from typing import Any

from api.ordering.recommender.candidates import Candidate, normalize_text

# --- CONSTANTS ----------------------------------------------------------------

DEFAULT_MIN_PICKS = 3
PRIOR_RATING = 4.0
PRIOR_WEIGHT_REVIEWS = 50
TASTE_BOOST = 0.35
FAVORITE_STORE_BOOST = 0.25
USUAL_ITEM_BOOST = 0.20
GROUP_BOOST = 0.30
GROUP_KEYWORDS = (
    "compartir",
    "combo",
    "familiar",
    "para 2",
    "para dos",
    "para 3",
    "para 4",
    "x8",
    "x10",
    "x12",
    "doble",
)


# --- MODELS -------------------------------------------------------------------


# A pick that survived validation: a real candidate, the LLM's reason, and whether the LLM chose it.
@dataclass(frozen=True)
class ValidatedPick:
    candidate: Candidate
    reason: str
    aligned: bool = True


# User-level preferences and context used to personalize deterministic ranking.
@dataclass(frozen=True)
class PersonalizationContext:
    taste: tuple[str, ...] = ()
    dietetic_restrictions: tuple[str, ...] = ()
    favorite_store_ids: frozenset[int] = field(default_factory=frozenset)
    usual_product_keys: frozenset[tuple[int, str]] = field(default_factory=frozenset)
    people: int | None = None


# --- HELPERS ------------------------------------------------------------------


# Bayesian rating: few reviews pull toward the prior, so 4.9 with 12 reviews loses to 4.4 with 320.
def weighted_rating(candidate: Candidate) -> float:
    rating = candidate.rating if candidate.rating is not None else PRIOR_RATING
    reviews = candidate.total_reviews
    prior_weight = PRIOR_WEIGHT_REVIEWS
    return (reviews * rating + prior_weight * PRIOR_RATING) / (reviews + prior_weight)


# Scores a candidate by combining Bayesian rating with taste, history, and group cues.
def personalization_score(
    candidate: Candidate, context: PersonalizationContext | None = None
) -> float:
    score = weighted_rating(candidate)
    if context is None:
        return score

    text = normalize_text(f"{candidate.name} {candidate.description} {candidate.store_name}")
    preference_terms = [
        normalize_text(term).strip()
        for term in (*context.taste, *context.dietetic_restrictions)
        if term and term.strip()
    ]
    if any(term in text for term in preference_terms):
        score += TASTE_BOOST
    if candidate.store_id in context.favorite_store_ids:
        score += FAVORITE_STORE_BOOST
    if (candidate.store_id, candidate.product_id) in context.usual_product_keys:
        score += USUAL_ITEM_BOOST
    if context.people is not None and context.people > 1:
        if any(keyword in text for keyword in GROUP_KEYWORDS):
            score += GROUP_BOOST
    return score


# --- VALIDATION ---------------------------------------------------------------


# Keeps only real, non-repeated refs and tops up to min_picks by personalized rating.
def validate_picks(
    picks: list[dict[str, Any]],
    candidates: list[Candidate],
    min_picks: int = DEFAULT_MIN_PICKS,
    context: PersonalizationContext | None = None,
) -> list[ValidatedPick]:
    by_ref = {candidate.ref: candidate for candidate in candidates}
    validated: list[ValidatedPick] = []
    used_refs: set[str] = set()
    for pick in picks:
        # 1. Invented or repeated refs are dropped; price and ETA always come from the candidate.
        ref = pick.get("ref")
        if ref not in by_ref or ref in used_refs:
            continue
        used_refs.add(ref)
        validated.append(ValidatedPick(by_ref[ref], str(pick.get("reason") or "")))

    # 2. Too few valid picks: complete with the best remaining candidates (sort is stable on ties).
    remaining = sorted(
        (c for c in candidates if c.ref not in used_refs),
        key=lambda candidate: personalization_score(candidate, context),
        reverse=True,
    )
    # 3. Fill-ins are flagged so callers never present them as what the user asked for.
    for candidate in remaining[: max(0, min_picks - len(validated))]:
        validated.append(ValidatedPick(candidate, "", aligned=False))
    return validated
