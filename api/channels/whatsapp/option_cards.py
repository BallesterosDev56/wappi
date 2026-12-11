from typing import Any

from api.core.outbound_message import OptionCard

# --- CONSTANTS ----------------------------------------------------------------

DEFAULT_CURRENCY = "COP"


# Option cards for the options a tool returned (only find_food shows cards).
def build_option_cards(tool_name: str, data: dict[str, Any]) -> list[OptionCard]:
    if tool_name != "find_food":
        return []
    return [
        OptionCard(
            ref=option["ref"],
            image_url=option.get("image_url"),
            store_name=option.get("store_name") or "",
            product_name=option["name"],
            price=int(option["price"]),
            currency=DEFAULT_CURRENCY,
            eta=option.get("eta"),
            rating=option.get("rating"),
            reason=option.get("reason"),
        )
        for option in data.get("options", [])
    ]
