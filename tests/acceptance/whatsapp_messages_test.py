import json
from typing import Any

import pytest

# --- CONSTANTS ----------------------------------------------------------------

WA_ID = "573001112233"
MAX_ROWS = 10
MAX_ROW_TITLE = 24
MAX_ROW_DESCRIPTION = 72
MAX_MESSAGES_PER_RECOMMENDATION = 4
LONG_TEXT = (
    "Hamburguesa doble con queso cheddar, tocineta crocante y salsa de la casa extra picante"
)
CHECKOUT_URL = "https://www.rappi.com.co/checkout/magic-abc"


# --- HELPERS ------------------------------------------------------------------


# One recommendation card with long texts, to exercise truncation.
def build_card(index: int) -> Any:
    from api.core.outbound_message import OptionCard

    return OptionCard(
        ref=f"p{index}",
        image_url=f"https://images.rappi.com/products/p-{index}.png",
        store_name=f"Tienda {index}",
        product_name=LONG_TEXT,
        price=28000 + index,
        currency="COP",
        eta="25-35 min",
        rating=4.5,
        reason="Porque te gusta el picante",
    )


# A list of choices with more rows than WhatsApp allows.
def build_option_list(row_count: int) -> Any:
    from api.core.outbound_message import ChoiceList, ChoiceRow

    return ChoiceList(
        kind="opt",
        body="Elige una opción",
        rows=[
            ChoiceRow(ref=f"p{i}", title=LONG_TEXT, description=LONG_TEXT * 2)
            for i in range(1, row_count + 1)
        ],
    )


# All WhatsApp messages of a rendered outbound, filtered by type.
def messages_of_type(messages: list[dict], message_type: str) -> list[dict]:
    return [message for message in messages if message["type"] == message_type]


# Every row of every interactive list in the rendered messages.
def list_rows(messages: list[dict]) -> list[dict]:
    rows = []
    for message in messages_of_type(messages, "interactive"):
        for section in message["interactive"]["action"]["sections"]:
            rows.extend(section["rows"])
    return rows


# Renders an outbound message for the test user.
def render(parts: list, card_images_enabled: bool = True) -> list[dict]:
    from api.channels.whatsapp import render_outbound
    from api.core.outbound_message import OutboundMessage

    return render_outbound(
        OutboundMessage(parts=parts), wa_id=WA_ID, card_images_enabled=card_images_enabled
    )


# --- TESTS: RENDERING ---------------------------------------------------------


# A recommendation is 3 image cards plus a choice list: never more than 4 messages.
def test_recommendation_is_at_most_four_messages() -> None:
    messages = render([*(build_card(i) for i in range(1, 6)), build_option_list(5)])
    assert len(messages) <= MAX_MESSAGES_PER_RECOMMENDATION
    assert len(messages_of_type(messages, "image")) == 3
    assert messages[-1]["type"] == "interactive"
    assert all(message["to"] == WA_ID for message in messages)
    assert all(message["messaging_product"] == "whatsapp" for message in messages)


# Image captions carry store, price, ETA, rating and reason from the card data.
def test_card_caption_has_template_data() -> None:
    image = messages_of_type(render([build_card(1)]), "image")[0]["image"]
    assert image["link"] == "https://images.rappi.com/products/p-1.png"
    caption = image["caption"]
    for expected in ("Tienda 1", "$28.001", "25-35 min", "4.5", "Porque te gusta el picante"):
        assert expected in caption


# With CARD_IMAGES_ENABLED=false the cards go out as text only.
def test_cards_without_images_are_text_only() -> None:
    messages = render([build_card(1), build_card(2), build_card(3)], card_images_enabled=False)
    assert messages_of_type(messages, "image") == []
    assert "Tienda 1" in json.dumps(messages, ensure_ascii=False)
    assert len(messages) <= MAX_MESSAGES_PER_RECOMMENDATION


# Lists keep at most 10 rows, titles of 24 and descriptions of 72 characters.
def test_list_respects_whatsapp_limits() -> None:
    rows = list_rows(render([build_option_list(15)]))
    assert len(rows) == MAX_ROWS
    assert all(len(row["title"]) <= MAX_ROW_TITLE for row in rows)
    assert all(len(row["description"]) <= MAX_ROW_DESCRIPTION for row in rows)
    assert [row["id"] for row in rows] == [f"opt:p{i}" for i in range(1, MAX_ROWS + 1)]


# Address lists use addr: ids.
def test_address_list_uses_addr_ids() -> None:
    from api.core.outbound_message import ChoiceList, ChoiceRow

    addresses = ChoiceList(
        kind="addr",
        body="¿A dónde lo enviamos?",
        rows=[ChoiceRow(ref="a1", title="Casa", description="Calle 1 # 2-3")],
    )
    assert [row["id"] for row in list_rows(render([addresses]))] == ["addr:a1"]


# The order summary prints exact money from numbers and the confirmation phrase.
def test_order_summary_is_a_template() -> None:
    from api.core.outbound_message import OrderSummary, SummaryLine

    summary = OrderSummary(
        store_name="Picante House",
        lines=[SummaryLine(name="Alitas picantes x8", units=1, price=40900)],
        delivery_fee=5000,
        total=45900,
        currency="COP",
        address_label="Casa",
        payment_note="pagas en el enlace de Rappi",
    )
    messages = render([summary])
    body = messages_of_type(messages, "text")[0]["text"]["body"]
    for expected in (
        "Picante House",
        "Alitas picantes x8",
        "$45.900",
        "Casa",
        "confirmo el pedido",
    ):
        assert expected in body


# Links are rendered exactly as the tool returned them.
def test_link_is_rendered_verbatim() -> None:
    from api.core.outbound_message import Link

    messages = render([Link(label="Paga aquí", url=CHECKOUT_URL)])
    assert CHECKOUT_URL in messages_of_type(messages, "text")[0]["text"]["body"]


# Colombian money format, from integers.
@pytest.mark.parametrize(
    ("amount", "expected"), [(45900, "$45.900"), (8000, "$8.000"), (1250000, "$1.250.000")]
)
def test_format_money(amount: int, expected: str) -> None:
    from api.channels.whatsapp import format_money

    assert format_money(amount, "COP") == expected


# --- TESTS: REPLY IDS ---------------------------------------------------------


# Valid opt: and addr: ids resolve to the ref they point at.
def test_valid_reply_ids_resolve() -> None:
    from api.channels.whatsapp import resolve_reply_id

    choice = resolve_reply_id("opt:p2", option_refs={"p1", "p2"}, address_refs={"a1"})
    assert (choice.kind, choice.ref) == ("opt", "p2")
    choice = resolve_reply_id("addr:a1", option_refs={"p1"}, address_refs={"a1"})
    assert (choice.kind, choice.ref) == ("addr", "a1")


# Reply ids are untrusted: unknown, malformed or cross-kind ids are rejected.
@pytest.mark.parametrize(
    "reply_id", ["opt:p9", "addr:a9", "opt:", "opt:a1", "addr:p1", "xyz:p1", "opt:p1;drop", "p1"]
)
def test_invalid_reply_ids_are_rejected(reply_id: str) -> None:
    from api.channels.whatsapp import InvalidReplyIdError, resolve_reply_id

    with pytest.raises(InvalidReplyIdError):
        resolve_reply_id(reply_id, option_refs={"p1", "p2"}, address_refs={"a1"})
