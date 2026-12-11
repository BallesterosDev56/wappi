from api.channels.whatsapp.money_format import format_money
from api.core.outbound_message import (
    ChoiceList,
    Link,
    OptionCard,
    OrderSummary,
    OutboundMessage,
    Text,
)

# --- CONSTANTS ----------------------------------------------------------------

MAX_CARDS = 3
MAX_MESSAGES = 4
MAX_ROWS = 10
MAX_ROW_TITLE = 24
MAX_ROW_DESCRIPTION = 72
LIST_BUTTON_LABEL = "Ver opciones"
MAX_BUTTON_LABEL = 20
CONFIRM_PHRASE = 'Escribe "confirmo el pedido" para continuar.'


# --- HELPERS ------------------------------------------------------------------


# Cuts text to a max length, adding an ellipsis when something was removed.
def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


# Base payload every Cloud API message shares.
def _base(wa_id: str, message_type: str) -> dict:
    return {"messaging_product": "whatsapp", "to": wa_id, "type": message_type}


# Wraps a string as a text message.
def _text_message(wa_id: str, body: str) -> dict:
    return {**_base(wa_id, "text"), "text": {"body": body}}


# Builds the card text (store, price, ETA, rating, reason) from structured data.
def _card_caption(card: OptionCard) -> str:
    lines = [f"*{card.store_name}*", card.product_name]
    lines.append(f"{format_money(card.price, card.currency)}")
    if card.eta:
        lines.append(f"⏱ {card.eta}")
    if card.rating is not None:
        lines.append(f"⭐ {card.rating}")
    if card.reason:
        lines.append(card.reason)
    return "\n".join(lines)


# Renders one card as an image with caption, or as text when it has no image or images are off.
def _render_card(card: OptionCard, wa_id: str, card_images_enabled: bool) -> dict:
    caption = _card_caption(card)
    if not card_images_enabled or not card.image_url:
        return _text_message(wa_id, caption)
    return {**_base(wa_id, "image"), "image": {"link": card.image_url, "caption": caption}}


# Renders a choice list as a WhatsApp interactive list with prefixed ids and trimmed texts.
def _render_choice_list(choices: ChoiceList, wa_id: str) -> dict:
    rows = [
        {
            "id": f"{choices.kind}:{row.ref}",
            "title": _truncate(row.title, MAX_ROW_TITLE),
            "description": _truncate(row.description, MAX_ROW_DESCRIPTION),
        }
        for row in choices.rows[:MAX_ROWS]
    ]
    return {
        **_base(wa_id, "interactive"),
        "interactive": {
            "type": "list",
            "body": {"text": choices.body},
            "action": {
                "button": _truncate(LIST_BUTTON_LABEL, MAX_BUTTON_LABEL),
                "sections": [{"title": "Opciones", "rows": rows}],
            },
        },
    }


# Builds the order recap text with exact money from the numbers.
def _render_order_summary(summary: OrderSummary, wa_id: str) -> dict:
    money = lambda amount: format_money(amount, summary.currency)  # noqa: E731
    lines = [f"*Pedido en {summary.store_name}*"]
    lines += [f"• {line.units} x {line.name}: {money(line.price)}" for line in summary.lines]
    lines += [
        f"Envío: {money(summary.delivery_fee)}",
        f"*Total: {money(summary.total)}*",
        f"Dirección: {summary.address_label}",
        summary.payment_note,
        CONFIRM_PHRASE,
    ]
    return _text_message(wa_id, "\n".join(lines))


# Moves a text that follows a run of cards in front of them, keeping everything else in order.
def _lead_cards_with_text(parts: list) -> list:
    ordered: list = []
    card_run: list[OptionCard] = []
    for part in parts:
        if isinstance(part, OptionCard):
            card_run.append(part)
            continue
        # 1. WhatsApp delivers images slower than text, so a text sent after cards lands among them.
        if isinstance(part, Text) and card_run:
            ordered.append(part)
            continue
        ordered.extend(card_run)
        card_run = []
        ordered.append(part)
    ordered.extend(card_run)
    return ordered


# Caps the whole outbound at MAX_MESSAGES, keeping a trailing choice list so the user can answer.
def _cap_messages(messages: list[dict]) -> list[dict]:
    if len(messages) <= MAX_MESSAGES:
        return messages
    if messages[-1]["type"] == "interactive":
        return [*messages[: MAX_MESSAGES - 1], messages[-1]]
    return messages[:MAX_MESSAGES]


# --- RENDERER -----------------------------------------------------------------


# Turns a channel-agnostic outbound message into WhatsApp Cloud API payloads.
def render_outbound(
    outbound: OutboundMessage, *, wa_id: str, card_images_enabled: bool
) -> list[dict]:
    messages: list[dict] = []
    card_count = 0
    # 1. The agent's comment on the cards goes first, so slow image delivery can't split the reply.
    for part in _lead_cards_with_text(list(outbound.parts)):
        # 2. Only the first MAX_CARDS cards go out so a recommendation stays within 4 messages.
        if isinstance(part, OptionCard):
            card_count += 1
            if card_count <= MAX_CARDS:
                messages.append(_render_card(part, wa_id, card_images_enabled))
        elif isinstance(part, ChoiceList):
            messages.append(_render_choice_list(part, wa_id))
        elif isinstance(part, OrderSummary):
            messages.append(_render_order_summary(part, wa_id))
        elif isinstance(part, Link):
            # 3. Links go out verbatim, they only come from tools.
            messages.append(_text_message(wa_id, f"{part.label}: {part.url}"))
        elif isinstance(part, Text):
            messages.append(_text_message(wa_id, part.body))
    # 4. A recommendation never exceeds MAX_MESSAGES, extra Text/Link parts are dropped.
    return _cap_messages(messages)
