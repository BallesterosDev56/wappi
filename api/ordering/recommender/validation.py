from dataclasses import dataclass
from typing import Any

from api.ordering.recommender.candidates import Candidate

# --- CONSTANTS ----------------------------------------------------------------

DEFAULT_MIN_PICKS = 3
PRIOR_RATING = 4.0
PRIOR_WEIGHT_REVIEWS = 50


# --- MODELS -------------------------------------------------------------------


# A pick that survived validation: a real candidate plus the reason the LLM gave.
@dataclass(frozen=True)
class ValidatedPick:
    candidate: Candidate
    reason: str


# --- HELPERS ------------------------------------------------------------------


# Bayesian rating: few reviews pull toward the prior, so 4.9 with 12 reviews loses to 4.4 with 320.
def weighted_rating(candidate: Candidate) -> float:
    rating = candidate.rating if candidate.rating is not None else PRIOR_RATING
    reviews = candidate.total_reviews
    prior_weight = PRIOR_WEIGHT_REVIEWS
    return (reviews * rating + prior_weight * PRIOR_RATING) / (reviews + prior_weight)


# --- VALIDATION ---------------------------------------------------------------


# Keeps only real, non-repeated refs and tops up to min_picks by weighted rating.
def validate_picks(
    picks: list[dict[str, Any]], candidates: list[Candidate], min_picks: int = DEFAULT_MIN_PICKS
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
        (c for c in candidates if c.ref not in used_refs), key=weighted_rating, reverse=True
    )
    for candidate in remaining[: max(0, min_picks - len(validated))]:
        validated.append(ValidatedPick(candidate, ""))
    return validated
