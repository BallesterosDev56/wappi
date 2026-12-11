import asyncio
import random
import re
import uuid
from typing import Any

import psycopg
import pytest

from tests.acceptance.builders import seed_user
from tests.acceptance.fakes import (
    HOME_ADDRESS_ID,
    MANUAL_CHECKOUT_URL,
    STORE_TYPE,
    FakeMcpTransport,
    build_view_cart,
)
from tests.acceptance.voice_builders import RecordingSender

pytestmark = pytest.mark.anyio

# --- CONSTANTS ----------------------------------------------------------------

WA_ID = "573001112233"
CART_TOTAL = 42500
MAX_AMOUNT = 10_000_000
SAMPLE_SEED = 20261211
RANDOM_SAMPLES = 4000
ADDRESS_LABEL = "Casa"
HANDOFF_NOTE = "pagas en el enlace de Rappi"

# Forty phrases a speech recognizer could produce near a confirmation: none may confirm.
FALSE_VOICE_CONFIRMATIONS = (
    "sí",
    "dale",
    "confirmo",
    "sí confirmo",
    "no confirmo el pedido",
    "confirmo el pedido pero cambia la bebida",
    "sí, confirmo el pedido",
    "ok",
    "listo",
    "de una",
    "hágale",
    "perfecto",
    "claro que sí",
    "está bien",
    "sí señor",
    "confirmado",
    "confirma el pedido",
    "confirmo los pedidos",
    "confirmamos el pedido",
    "confirmo el pedido de ayer",
    "confirmo el pedido confirmo el pedido",
    "confirmo el",
    "el pedido",
    "confirmo pedido",
    "yo confirmo el pedido",
    "no, no confirmo el pedido",
    "todavía no confirmo el pedido",
    "creo que confirmo el pedido",
    "tal vez confirmo el pedido",
    "confirmo el pedido no",
    "confirmo el pedido mañana",
    "después confirmo el pedido",
    "conformo el pedido",
    "confirmo el pedí",
    "confirmó la pedida",
    "sí sí sí",
    "ajá",
    "mmm",
    "",
    "cancela el pedido",
)
TRUE_VOICE_CONFIRMATIONS = (
    "confirmo el pedido",
    "Confirmo el pedido.",
    "¡CONFIRMO EL PEDIDO!",
    "  confirmo   el   pedido  ",
    "Confirmó el pedido",
    "confirmo, el pedido",
    "CONFÍRMO EL PEDÍDO",
)

# Hand-checked amounts that validate the oracle below as much as the code under test.
GOLDEN_AMOUNTS = {
    0: "cero pesos",
    1: "un peso",
    2: "dos pesos",
    10: "diez pesos",
    15: "quince pesos",
    16: "dieciséis pesos",
    20: "veinte pesos",
    21: "veintiún pesos",
    22: "veintidós pesos",
    26: "veintiséis pesos",
    30: "treinta pesos",
    31: "treinta y un pesos",
    99: "noventa y nueve pesos",
    100: "cien pesos",
    101: "ciento un pesos",
    115: "ciento quince pesos",
    200: "doscientos pesos",
    500: "quinientos pesos",
    700: "setecientos pesos",
    900: "novecientos pesos",
    999: "novecientos noventa y nueve pesos",
    1000: "mil pesos",
    1001: "mil un pesos",
    1100: "mil cien pesos",
    2000: "dos mil pesos",
    8900: "ocho mil novecientos pesos",
    21000: "veintiún mil pesos",
    31000: "treinta y un mil pesos",
    42500: "cuarenta y dos mil quinientos pesos",
    45900: "cuarenta y cinco mil novecientos pesos",
    100000: "cien mil pesos",
    101000: "ciento un mil pesos",
    121500: "ciento veintiún mil quinientos pesos",
    999999: "novecientos noventa y nueve mil novecientos noventa y nueve pesos",
    1000000: "un millón de pesos",
    1000001: "un millón un pesos",
    1500000: "un millón quinientos mil pesos",
    2000000: "dos millones de pesos",
    2500750: "dos millones quinientos mil setecientos cincuenta pesos",
    9999999: (
        "nueve millones novecientos noventa y nueve mil novecientos noventa y nueve pesos"
    ),
    10000000: "diez millones de pesos",
}

UNITS = (
    "", "un", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "diez",
    "once", "doce", "trece", "catorce", "quince", "dieciséis", "diecisiete", "dieciocho",
    "diecinueve", "veinte", "veintiún", "veintidós", "veintitrés", "veinticuatro",
    "veinticinco", "veintiséis", "veintisiete", "veintiocho", "veintinueve",
)
TENS = ("", "", "", "treinta", "cuarenta", "cincuenta", "sesenta", "setenta", "ochenta",
        "noventa")
HUNDREDS = ("", "ciento", "doscientos", "trescientos", "cuatrocientos", "quinientos",
            "seiscientos", "setecientos", "ochocientos", "novecientos")


# --- ORACLE -------------------------------------------------------------------


# Spells 1..999 the way it is said before "mil"/"pesos" (apocopated "un", "veintiún").
def oracle_below_thousand(number: int) -> str:
    if number == 100:
        return "cien"
    hundreds, rest = divmod(number, 100)
    words = [HUNDREDS[hundreds]] if hundreds else []
    if rest < 30:
        words.append(UNITS[rest])
    else:
        tens, unit = divmod(rest, 10)
        words.append(TENS[tens] + (f" y {UNITS[unit]}" if unit else ""))
    return " ".join(word for word in words if word)


# Independent reference speller for 0..10.000.000 pesos.
def oracle_amount(amount: int) -> str:
    if amount == 0:
        return "cero pesos"
    millions, rest = divmod(amount, 1_000_000)
    thousands, units = divmod(rest, 1000)
    words = []
    if millions:
        millions_words = f"{oracle_below_thousand(millions)} millones"
        words.append("un millón" if millions == 1 else millions_words)
    if thousands:
        words.append("mil" if thousands == 1 else f"{oracle_below_thousand(thousands)} mil")
    if units:
        words.append(oracle_below_thousand(units))
    currency = "peso" if amount == 1 else "pesos"
    joiner = " de " if millions and not rest else " "
    return " ".join(words) + joiner + currency


# Sample of amounts: exhaustive low range, every round thousand and a seeded random spread.
def sampled_amounts() -> list[int]:
    generator = random.Random(SAMPLE_SEED)
    amounts = set(range(0, 2001))
    amounts.update(range(0, MAX_AMOUNT + 1, 1000))
    amounts.update(range(0, MAX_AMOUNT + 1, 100_000))
    amounts.update(generator.randint(0, MAX_AMOUNT) for _ in range(RANDOM_SAMPLES))
    amounts.update({MAX_AMOUNT, MAX_AMOUNT - 1, 1_000_001, 1_001_000})
    return sorted(amounts)


# --- HELPERS ------------------------------------------------------------------


# OrderConfirmationService over the real intent table and the fake MCP.
def build_service(session_factory: Any, transport: FakeMcpTransport, order_mode: str) -> Any:
    from api.db_services.order_intent_db_service import OrderIntentDbService
    from api.ordering.confirmation import OrderConfirmationService
    from api.ordering.mcp_gateway import McpGateway

    return OrderConfirmationService(
        intents=OrderIntentDbService(session_factory),
        gateway=McpGateway(transport=transport, writes_enabled=True),
        order_mode=order_mode,
        max_total=1_000_000,
        max_per_day=3,
    )


# The voice handler under test; the LLM labeler always says CONFIRM (the worst case).
def build_handler(session_factory: Any, sender: RecordingSender, labels: list[str]) -> Any:
    from api.db_services.order_intent_db_service import OrderIntentDbService
    from api.voice.confirmation import VoiceConfirmationHandler

    # Records what reached the small classifier model and always answers CONFIRM.
    async def label_confirmation(text: str) -> str:
        labels.append(text)
        return "CONFIRM"

    return VoiceConfirmationHandler(
        intents=OrderIntentDbService(session_factory),
        sender=sender,
        label_confirmation=label_confirmation,
    )


# Proposes the cart the way request_order_confirmation does and returns the Proposal.
async def propose(service: Any, user_id: uuid.UUID) -> Any:
    return await service.propose(
        user_id=user_id, channel="whatsapp_call", store_type=STORE_TYPE, address_id=HOME_ADDRESS_ID
    )


# Status of the user's most recent intent.
def latest_status(connection: psycopg.Connection, user_id: uuid.UUID) -> str:
    return connection.execute(
        "SELECT status FROM order_intents WHERE user_id = %s ORDER BY created_at DESC LIMIT 1",
        (user_id,),
    ).fetchone()[0]


# --- FIXTURES -----------------------------------------------------------------


# A known user.
@pytest.fixture
def user_id(db_connection: psycopg.Connection) -> uuid.UUID:
    return seed_user(db_connection, WA_ID, rappi_user_id="987654321")


# A fake MCP whose cart totals 42.500 COP.
@pytest.fixture
def transport() -> FakeMcpTransport:
    return FakeMcpTransport({"view_cart": build_view_cart(CART_TOTAL)})


# --- TESTS: AMOUNT IN WORDS ---------------------------------------------------


# The oracle agrees with the hand-checked table, so the sweep below means something.
def test_oracle_matches_golden_table() -> None:
    for amount, words in GOLDEN_AMOUNTS.items():
        assert oracle_amount(amount) == words, amount


# Hand-checked amounts, including 42500 -> "cuarenta y dos mil quinientos pesos".
@pytest.mark.parametrize(("amount", "words"), sorted(GOLDEN_AMOUNTS.items()))
def test_amount_in_spanish_words_golden(amount: int, words: str) -> None:
    from api.voice.spoken_amount import amount_in_spanish_words

    assert amount_in_spanish_words(amount) == words


# Correct across 0..10.000.000: every value below 2001, every thousand and a random spread.
def test_amount_in_spanish_words_sweep() -> None:
    from api.voice.spoken_amount import amount_in_spanish_words

    wrong = [a for a in sampled_amounts() if amount_in_spanish_words(a) != oracle_amount(a)]
    assert wrong == [], wrong[:10]


# Out of range or non-integer amounts are refused instead of being spoken wrong.
@pytest.mark.parametrize("amount", [-1, MAX_AMOUNT + 1, 10.5])
def test_amount_out_of_range_raises(amount: Any) -> None:
    from api.voice.spoken_amount import amount_in_spanish_words

    with pytest.raises((ValueError, TypeError)):
        amount_in_spanish_words(amount)


# --- TESTS: EXPLICIT PHRASE ---------------------------------------------------


# 40 near-confirmations give 0 CONFIRM, even when the LLM classifier says CONFIRM.
@pytest.mark.parametrize("utterance", FALSE_VOICE_CONFIRMATIONS)
def test_near_confirmations_never_confirm(utterance: str) -> None:
    from api.ordering.confirmation import ConfirmationLabel
    from api.voice.confirmation import classify_voice_confirmation

    assert len(FALSE_VOICE_CONFIRMATIONS) == 40
    assert classify_voice_confirmation(utterance, "CONFIRM") != ConfirmationLabel.CONFIRM


# Only the normalized phrase "confirmo el pedido" confirms, whatever the LLM label is.
@pytest.mark.parametrize("utterance", TRUE_VOICE_CONFIRMATIONS)
@pytest.mark.parametrize("llm_label", ["CONFIRM", "UNCLEAR", None])
def test_exact_phrase_confirms(utterance: str, llm_label: str | None) -> None:
    from api.ordering.confirmation import ConfirmationLabel
    from api.voice.confirmation import classify_voice_confirmation

    assert classify_voice_confirmation(utterance, llm_label) == ConfirmationLabel.CONFIRM


# Other labels pass through like in §6 (cancel stays cancel, change stays change).
def test_other_labels_follow_section_6() -> None:
    from api.ordering.confirmation import ConfirmationLabel
    from api.voice.confirmation import classify_voice_confirmation

    assert classify_voice_confirmation("cancela todo", "CANCEL") == ConfirmationLabel.CANCEL
    assert classify_voice_confirmation("cambia la bebida", "CHANGE") == ConfirmationLabel.CHANGE
    assert classify_voice_confirmation("eh", "garbage") == ConfirmationLabel.UNCLEAR
    assert classify_voice_confirmation("eh", None) == ConfirmationLabel.UNCLEAR


# --- TESTS: SPOKEN SUMMARY ----------------------------------------------------


# Spoken summary: §6 template, total in words and "di"; the chat gets it in digits, same step.
async def test_spoken_summary_and_chat_summary(
    session_factory: Any, transport: FakeMcpTransport, user_id: uuid.UUID
) -> None:
    from api.core.outbound_message import OrderSummary

    sender = RecordingSender()
    handler = build_handler(session_factory, sender, [])
    proposal = await propose(build_service(session_factory, transport, "handoff"), user_id)
    spoken = await handler.present_proposal(
        wa_id=WA_ID, proposal=proposal, address_label=ADDRESS_LABEL, payment_note=HANDOFF_NOTE
    )
    assert "Picante House" in spoken
    assert "cuarenta y dos mil quinientos pesos" in spoken
    assert "con envío" in spoken and ADDRESS_LABEL in spoken and HANDOFF_NOTE in spoken
    assert "di: confirmo el pedido" in spoken.lower()
    assert "escribe" not in spoken.lower()
    assert not re.search(r"42[.,]?500|37[.,]?500|5[.,]?000", spoken), spoken
    assert "http" not in spoken and "$" not in spoken and "COP" not in spoken
    summaries = sender.parts(OrderSummary)
    assert len(summaries) == 1
    assert sender.sent[0][0] == WA_ID
    assert summaries[0].total == CART_TOTAL
    assert summaries[0].store_name == "Picante House"
    assert summaries[0].address_label == ADDRESS_LABEL


# --- TESTS: TRANSCRIPTS WITH A PENDING INTENT ---------------------------------


# Without a PENDING intent the transcript is not the handler's: it returns None (goes to the LLM).
async def test_no_pending_intent_lets_transcript_through(
    session_factory: Any, transport: FakeMcpTransport, user_id: uuid.UUID
) -> None:
    labels: list[str] = []
    handler = build_handler(session_factory, RecordingSender(), labels)
    service = build_service(session_factory, transport, "dry_run")
    assert await handler.pending_for(user_id) is False
    reply = await handler.handle_transcript(
        user_id=user_id, wa_id=WA_ID, transcript="quiero sushi", confirmation=service
    )
    assert reply is None
    assert labels == []


# With PENDING, "sí" is decided by code: the question is repeated and nothing is ordered.
async def test_pending_intent_near_confirmation_repeats_question(
    session_factory: Any,
    transport: FakeMcpTransport,
    user_id: uuid.UUID,
    db_connection: psycopg.Connection,
) -> None:
    handler = build_handler(session_factory, RecordingSender(), [])
    service = build_service(session_factory, transport, "dry_run")
    await propose(service, user_id)
    assert await handler.pending_for(user_id) is True
    reply = await handler.handle_transcript(
        user_id=user_id, wa_id=WA_ID, transcript="sí", confirmation=service
    )
    assert reply is not None and "confirmo el pedido" in reply.lower()
    assert latest_status(db_connection, user_id) == "PENDING"
    assert transport.calls_to("place_order") == []


# The second unclear answer cancels the intent, as in §6.
async def test_second_unclear_cancels(
    session_factory: Any,
    transport: FakeMcpTransport,
    user_id: uuid.UUID,
    db_connection: psycopg.Connection,
) -> None:
    handler = build_handler(session_factory, RecordingSender(), [])
    service = build_service(session_factory, transport, "dry_run")
    await propose(service, user_id)
    for transcript in ("dale", "sí confirmo"):
        await handler.handle_transcript(
            user_id=user_id, wa_id=WA_ID, transcript=transcript, confirmation=service
        )
    assert latest_status(db_connection, user_id) == "CANCELLED"


# The exact phrase places the order in dry_run and the reply is a fixed receipt phrase.
async def test_exact_phrase_places_in_dry_run(
    session_factory: Any,
    transport: FakeMcpTransport,
    user_id: uuid.UUID,
    db_connection: psycopg.Connection,
) -> None:
    sender = RecordingSender()
    handler = build_handler(session_factory, sender, [])
    service = build_service(session_factory, transport, "dry_run")
    await propose(service, user_id)
    reply = await handler.handle_transcript(
        user_id=user_id, wa_id=WA_ID, transcript="Confirmo el pedido.", confirmation=service
    )
    assert latest_status(db_connection, user_id) == "PLACED"
    assert "listo" in reply.lower()
    assert sender.sent, "the receipt also goes to the chat"
    assert transport.calls_to("place_order") == []


# In handoff the checkout link goes to the chat and is never spoken.
async def test_handoff_link_goes_to_chat_not_voice(
    session_factory: Any, transport: FakeMcpTransport, user_id: uuid.UUID
) -> None:
    from api.core.outbound_message import Link

    sender = RecordingSender()
    handler = build_handler(session_factory, sender, [])
    service = build_service(session_factory, transport, "handoff")
    await propose(service, user_id)
    reply = await handler.handle_transcript(
        user_id=user_id, wa_id=WA_ID, transcript="confirmo el pedido", confirmation=service
    )
    assert "http" not in reply and "rappi.com" not in reply
    assert "enlace al chat" in reply.lower()
    assert [link.url for link in sender.parts(Link)] == [MANUAL_CHECKOUT_URL]


# Voice and text confirming at once run the ORDER_MODE action exactly once.
async def test_voice_and_text_confirm_at_once_execute_once(
    session_factory: Any,
    transport: FakeMcpTransport,
    user_id: uuid.UUID,
    db_connection: psycopg.Connection,
) -> None:
    sender = RecordingSender()
    handler = build_handler(session_factory, sender, [])
    voice_service = build_service(session_factory, transport, "handoff")
    text_service = build_service(session_factory, transport, "handoff")
    await propose(voice_service, user_id)
    transport.set_delay("view_cart", 0.05)
    voice = handler.handle_transcript(
        user_id=user_id, wa_id=WA_ID, transcript="confirmo el pedido", confirmation=voice_service
    )
    text = text_service.decide(user_id=user_id, label="CONFIRM")
    await asyncio.gather(voice, text)
    assert len(transport.calls_to("get_manual_checkout_link")) == 1
    placed = db_connection.execute(
        "SELECT count(*) FROM order_intents WHERE user_id = %s AND status = 'PLACED'", (user_id,)
    ).fetchone()[0]
    assert placed == 1
