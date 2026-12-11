import re
from enum import StrEnum


class ConfirmationLabel(StrEnum):
    CONFIRM = "CONFIRM"
    CHANGE = "CHANGE"
    CANCEL = "CANCEL"
    UNCLEAR = "UNCLEAR"


def classify_confirmation(text: str, llm_label: ConfirmationLabel | str) -> ConfirmationLabel:
    try:
        label = ConfirmationLabel(llm_label)
    except ValueError:
        return ConfirmationLabel.UNCLEAR
    if label != ConfirmationLabel.CONFIRM:
        return label
    normalized = text.casefold().strip()
    explicit = bool(re.search(r"\bconfirmo(?:\s+el\s+pedido)?\b", normalized))
    blocked = (
        "no",
        "nunca",
        "jamás",
        "jamas",
        "ni",
        "todavía",
        "todavia",
        "creo",
        "tal vez",
        "quizá",
        "quiza",
        "quizás",
        "quizas",
        "luego",
        "después",
        "despues",
        "pero",
        "aunque",
    )
    if (
        not explicit
        or any(word in normalized for word in blocked)
        or "?" in normalized
        or "¿" in normalized
        or "confirmaría" in normalized
        or "confirmaria" in normalized
    ):
        return ConfirmationLabel.UNCLEAR
    return ConfirmationLabel.CONFIRM
