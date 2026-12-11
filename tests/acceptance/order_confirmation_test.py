import asyncio
import uuid
from typing import Any

import psycopg
import pytest

from tests.acceptance.builders import seed_user
from tests.acceptance.fakes import (
    ADD_CARD_URL,
    HOME_ADDRESS_ID,
    MANUAL_CHECKOUT_URL,
    PAYMENT_METHODS_EMPTY,
    STORE_TYPE,
    FakeMcpTransport,
    build_view_cart,
)

# --- CONSTANTS ----------------------------------------------------------------

WA_ID = "573001112233"
CART_TOTAL = 45900
CHANGED_TOTAL = 52900
MAX_TOTAL = 100000
MAX_PER_DAY = 3
PAY_DEBT_URL = "https://www.rappi.com.co/debt/magic-xyz"

FALSE_CONFIRMATIONS = (
    "ok",
    "ajá",
    "sí pero sin cebolla",
    "dale",
    "listo",
    "bueno",
    "va",
    "hágale",
    "perfecto",
    "claro",
    "de una",
    "sí sí",
    "👍",
    "mmm",
    "está bien",
    "parece bien",
    "no",
    "no confirmo",
    "no, confirmo después",
    "no lo confirmo todavía",
    "todavía no confirmo",
    "jamás confirmo eso",
    "nunca confirmo sin ver",
    "ni confirmo ni nada",
    "confirmo pero agrega papas",
    "aunque confirmo, cambia la bebida",
    "confirmo? cuánto era",
    "¿confirmo?",
    "creo que confirmo",
    "tal vez confirmo",
    "quizás confirmo",
    "quizá confirmo luego",
    "luego confirmo",
    "después confirmo",
    "confirmaría si fuera más barato",
    "no sé si confirmar",
    "no quiero confirmar",
    "confirmo, no, mejor no",
    "cancela",
    "cambia la dirección",
)
TRUE_CONFIRMATIONS = ("confirmo el pedido", "Confirmo el pedido", "sí, confirmo", "confirmo")


# --- HELPERS ------------------------------------------------------------------


# The service under test, over the real intent table and a fake MCP with writes on.
def build_service(
    session_factory: Any,
    transport: FakeMcpTransport,
    order_mode: str,
    max_total: int = MAX_TOTAL,
    max_per_day: int = MAX_PER_DAY,
) -> Any:
    from api.db_services.order_intent_db_service import OrderIntentDbService
    from api.ordering.confirmation import OrderConfirmationService
    from api.ordering.mcp_gateway import McpGateway

    return OrderConfirmationService(
        intents=OrderIntentDbService(session_factory),
        gateway=McpGateway(transport=transport, writes_enabled=True),
        order_mode=order_mode,
        max_total=max_total,
        max_per_day=max_per_day,
    )


# Proposes an order for the user's cart, the way request_order_confirmation does.
async def propose(service: Any, user_id: uuid.UUID) -> Any:
    return await service.propose(
        user_id=user_id, channel="whatsapp", store_type=STORE_TYPE, address_id=HOME_ADDRESS_ID
    )


# Status and order mode of the user's most recent intent.
def latest_intent(connection: psycopg.Connection, user_id: uuid.UUID) -> dict[str, Any]:
    cursor = connection.execute(
        "SELECT status, order_mode, total_minor, currency, unclear_count, rappi_order_id, "
        "error_code, cart_hash, decided_at FROM order_intents WHERE user_id = %s "
        "ORDER BY created_at DESC LIMIT 1",
        (user_id,),
    )
    row = cursor.fetchone()
    return dict(zip([column.name for column in cursor.description], row, strict=True))


# Count of intents a user has, whatever their status.
def intent_count(connection: psycopg.Connection, user_id: uuid.UUID) -> int:
    return connection.execute(
        "SELECT count(*) FROM order_intents WHERE user_id = %s", (user_id,)
    ).fetchone()[0]


# --- FIXTURES -----------------------------------------------------------------


# A known user in the database.
@pytest.fixture
def user_id(db_connection: psycopg.Connection) -> uuid.UUID:
    return seed_user(db_connection, WA_ID, rappi_user_id="987654321")


# A fake MCP whose cart totals 45.900 COP.
@pytest.fixture
def transport() -> FakeMcpTransport:
    return FakeMcpTransport({"view_cart": build_view_cart(CART_TOTAL)})


# --- TESTS: CLASSIFIER --------------------------------------------------------


# Even when the LLM says CONFIRM, ambiguous, hedged or negated phrases never become CONFIRM.
@pytest.mark.parametrize("text", FALSE_CONFIRMATIONS)
def test_false_confirmations_are_never_confirm(text: str) -> None:
    from api.ordering.confirmation import ConfirmationLabel, classify_confirmation

    assert len(FALSE_CONFIRMATIONS) == 40
    assert classify_confirmation(text, ConfirmationLabel.CONFIRM) != ConfirmationLabel.CONFIRM


# An explicit confirmation verb with no negation is CONFIRM when the LLM agrees.
@pytest.mark.parametrize("text", TRUE_CONFIRMATIONS)
def test_explicit_confirmations_are_confirm(text: str) -> None:
    from api.ordering.confirmation import ConfirmationLabel, classify_confirmation

    assert classify_confirmation(text, ConfirmationLabel.CONFIRM) == ConfirmationLabel.CONFIRM


# The rules can only downgrade: they never turn another LLM label into CONFIRM.
def test_rules_never_upgrade_to_confirm() -> None:
    from api.ordering.confirmation import ConfirmationLabel, classify_confirmation

    for label in (ConfirmationLabel.CHANGE, ConfirmationLabel.CANCEL, ConfirmationLabel.UNCLEAR):
        assert classify_confirmation("confirmo el pedido", label) == label


# --- TESTS: PROPOSE -----------------------------------------------------------


# Proposing freezes the cart: a PENDING intent with total in minor units, hash and expiry.
@pytest.mark.anyio
async def test_propose_creates_pending_intent(
    session_factory: Any, transport: FakeMcpTransport, user_id: uuid.UUID, db_connection: Any
) -> None:
    service = build_service(session_factory, transport, "dry_run")
    proposal = await propose(service, user_id)
    assert proposal.outcome == "PENDING"
    intent = latest_intent(db_connection, user_id)
    assert (intent["status"], intent["total_minor"], intent["currency"]) == (
        "PENDING",
        CART_TOTAL * 100,
        "COP",
    )
    assert intent["cart_hash"]
    expires_in = db_connection.execute(
        "SELECT extract(epoch FROM expires_at - created_at) FROM order_intents WHERE user_id = %s",
        (user_id,),
    ).fetchone()[0]
    assert 170 <= float(expires_in) <= 190
    assert transport.calls_to("place_order") == []


# A cart below the store minimum is not proposed.
@pytest.mark.anyio
async def test_propose_rejects_cart_below_minimum(
    session_factory: Any, user_id: uuid.UUID, db_connection: Any
) -> None:
    cart = build_view_cart(CART_TOTAL)
    cart["cart_data"]["minimum_order"] = {"minimum": 60000, "missing": 14100}
    service = build_service(session_factory, FakeMcpTransport({"view_cart": cart}), "dry_run")
    assert (await propose(service, user_id)).outcome == "BELOW_MINIMUM"
    assert intent_count(db_connection, user_id) == 0


# In live mode without a payment method, the add-card link is sent at proposal time.
@pytest.mark.anyio
async def test_live_without_payment_method_sends_add_card_link(
    session_factory: Any, transport: FakeMcpTransport, user_id: uuid.UUID, db_connection: Any
) -> None:
    transport.set_response("get_user_payment_methods", PAYMENT_METHODS_EMPTY)
    service = build_service(session_factory, transport, "live")
    proposal = await propose(service, user_id)
    assert (proposal.outcome, proposal.link) == ("NEEDS_PAYMENT_METHOD", ADD_CARD_URL)
    assert intent_count(db_connection, user_id) == 0


# Live mode refuses a cart above ORDER_MAX_TOTAL; dry_run does not apply the cap.
@pytest.mark.anyio
async def test_live_respects_max_total(
    session_factory: Any, transport: FakeMcpTransport, user_id: uuid.UUID
) -> None:
    live = build_service(session_factory, transport, "live", max_total=CART_TOTAL - 1)
    assert (await propose(live, user_id)).outcome == "OVER_LIMIT"
    dry = build_service(session_factory, transport, "dry_run", max_total=CART_TOTAL - 1)
    assert (await propose(dry, user_id)).outcome == "PENDING"


# Live mode refuses a new order once ORDER_MAX_PER_DAY live orders were placed today.
@pytest.mark.anyio
async def test_live_respects_max_orders_per_day(
    session_factory: Any, transport: FakeMcpTransport, user_id: uuid.UUID
) -> None:
    service = build_service(session_factory, transport, "live", max_per_day=1)
    await propose(service, user_id)
    assert (await service.decide(user_id=user_id, label="CONFIRM")).outcome == "PLACED"
    assert (await propose(service, user_id)).outcome == "DAILY_LIMIT"


# --- TESTS: DECIDE ------------------------------------------------------------


# dry_run registers the order without touching place_order or checkout links.
@pytest.mark.anyio
async def test_dry_run_confirm_places_without_mcp_action(
    session_factory: Any, transport: FakeMcpTransport, user_id: uuid.UUID, db_connection: Any
) -> None:
    service = build_service(session_factory, transport, "dry_run")
    await propose(service, user_id)
    result = await service.decide(user_id=user_id, label="CONFIRM")
    assert result.outcome == "PLACED"
    assert transport.calls_to("place_order") == []
    assert transport.calls_to("get_manual_checkout_link") == []
    intent = latest_intent(db_connection, user_id)
    assert (intent["status"], intent["order_mode"]) == ("PLACED", "dry_run")
    assert intent["decided_at"] is not None


# handoff sends the manual checkout link and never charges.
@pytest.mark.anyio
async def test_handoff_confirm_sends_checkout_link(
    session_factory: Any, transport: FakeMcpTransport, user_id: uuid.UUID, db_connection: Any
) -> None:
    service = build_service(session_factory, transport, "handoff")
    await propose(service, user_id)
    result = await service.decide(user_id=user_id, label="CONFIRM")
    assert (result.outcome, result.link) == ("PLACED", MANUAL_CHECKOUT_URL)
    assert transport.calls_to("place_order") == []
    assert len(transport.calls_to("get_manual_checkout_link")) == 1
    intent = latest_intent(db_connection, user_id)
    assert (intent["status"], intent["order_mode"]) == ("PLACED", "handoff")


# live calls place_order(confirm=true) with the flow's store_type and no user_id.
@pytest.mark.anyio
async def test_live_confirm_calls_place_order(
    session_factory: Any, transport: FakeMcpTransport, user_id: uuid.UUID, db_connection: Any
) -> None:
    service = build_service(session_factory, transport, "live")
    await propose(service, user_id)
    result = await service.decide(user_id=user_id, label="CONFIRM")
    assert result.outcome == "PLACED"
    sent = transport.calls_to("place_order")
    assert len(sent) == 1
    assert sent[0]["confirm"] is True and sent[0]["store_type"] == STORE_TYPE
    assert "user_id" not in sent[0]
    intent = latest_intent(db_connection, user_id)
    assert (intent["status"], intent["order_mode"], intent["rappi_order_id"]) == (
        "PLACED",
        "live",
        "7770001",
    )


# A debt error fails the intent and hands over the pay_debt_url from the tool.
@pytest.mark.anyio
async def test_live_debt_error_fails_with_pay_debt_link(
    session_factory: Any, transport: FakeMcpTransport, user_id: uuid.UUID, db_connection: Any
) -> None:
    transport.set_response(
        "place_order",
        {
            "status": "error",
            "error_code": "user_has_debt",
            "message": "Debes un pedido anterior",
            "debt": 12000,
            "pay_debt_url": PAY_DEBT_URL,
        },
    )
    service = build_service(session_factory, transport, "live")
    await propose(service, user_id)
    result = await service.decide(user_id=user_id, label="CONFIRM")
    assert (result.outcome, result.link) == ("FAILED", PAY_DEBT_URL)
    intent = latest_intent(db_connection, user_id)
    assert (intent["status"], intent["error_code"]) == ("FAILED", "user_has_debt")
    assert len(transport.calls_to("place_order")) == 1


# A payment-method error fails the intent and offers the manual checkout link.
@pytest.mark.anyio
async def test_live_payment_error_offers_checkout_link(
    session_factory: Any, transport: FakeMcpTransport, user_id: uuid.UUID
) -> None:
    transport.set_response(
        "place_order",
        {"status": "error", "error_code": "payment_method_challenge_required", "message": "3DS"},
    )
    service = build_service(session_factory, transport, "live")
    await propose(service, user_id)
    result = await service.decide(user_id=user_id, label="CONFIRM")
    assert (result.outcome, result.link) == ("FAILED", MANUAL_CHECKOUT_URL)


# Two simultaneous confirmations on real Postgres place the order exactly once.
@pytest.mark.anyio
async def test_concurrent_confirmations_place_order_once(
    session_factory: Any, transport: FakeMcpTransport, user_id: uuid.UUID, db_connection: Any
) -> None:
    service = build_service(session_factory, transport, "live")
    await propose(service, user_id)
    transport.set_delay("view_cart", 0.05)
    results = await asyncio.gather(
        service.decide(user_id=user_id, label="CONFIRM"),
        service.decide(user_id=user_id, label="CONFIRM"),
    )
    assert len(transport.calls_to("place_order")) == 1
    assert sorted(result.outcome for result in results).count("PLACED") == 1
    assert latest_intent(db_connection, user_id)["status"] == "PLACED"


# If the cart total changed since the proposal, the intent is cancelled and nothing is charged.
@pytest.mark.anyio
async def test_changed_total_cancels_intent(
    session_factory: Any, transport: FakeMcpTransport, user_id: uuid.UUID, db_connection: Any
) -> None:
    service = build_service(session_factory, transport, "live")
    await propose(service, user_id)
    transport.set_response("view_cart", build_view_cart(CHANGED_TOTAL))
    result = await service.decide(user_id=user_id, label="CONFIRM")
    assert result.outcome == "CART_CHANGED"
    assert transport.calls_to("place_order") == []
    assert latest_intent(db_connection, user_id)["status"] == "CANCELLED"


# Same total but different products also counts as a changed cart (hash check).
@pytest.mark.anyio
async def test_changed_cart_hash_cancels_intent(
    session_factory: Any, transport: FakeMcpTransport, user_id: uuid.UUID, db_connection: Any
) -> None:
    service = build_service(session_factory, transport, "live")
    await propose(service, user_id)
    swapped = build_view_cart(CART_TOTAL, lines=(("p-1003", "Tacos al pastor", 1, 28000),))
    transport.set_response("view_cart", swapped)
    assert (await service.decide(user_id=user_id, label="CONFIRM")).outcome == "CART_CHANGED"
    assert transport.calls_to("place_order") == []
    assert latest_intent(db_connection, user_id)["status"] == "CANCELLED"


# After 3 minutes the intent expires and a late confirmation charges nothing.
@pytest.mark.anyio
async def test_expired_intent_is_not_placed(
    session_factory: Any, transport: FakeMcpTransport, user_id: uuid.UUID, db_connection: Any
) -> None:
    service = build_service(session_factory, transport, "live")
    await propose(service, user_id)
    db_connection.execute(
        "UPDATE order_intents SET expires_at = now() - interval '1 second' WHERE user_id = %s",
        (user_id,),
    )
    assert (await service.decide(user_id=user_id, label="CONFIRM")).outcome == "EXPIRED"
    assert transport.calls_to("place_order") == []
    assert latest_intent(db_connection, user_id)["status"] == "EXPIRED"


# The first UNCLEAR repeats the question; the second cancels the intent.
@pytest.mark.anyio
async def test_second_unclear_cancels(
    session_factory: Any, transport: FakeMcpTransport, user_id: uuid.UUID, db_connection: Any
) -> None:
    service = build_service(session_factory, transport, "live")
    await propose(service, user_id)
    assert (await service.decide(user_id=user_id, label="UNCLEAR")).outcome == "REPEAT_QUESTION"
    intent = latest_intent(db_connection, user_id)
    assert (intent["status"], intent["unclear_count"]) == ("PENDING", 1)
    assert (await service.decide(user_id=user_id, label="UNCLEAR")).outcome == "CANCELLED"
    assert latest_intent(db_connection, user_id)["status"] == "CANCELLED"
    assert transport.calls_to("place_order") == []


# CHANGE and CANCEL both cancel the live intent without charging.
@pytest.mark.anyio
@pytest.mark.parametrize("label", ["CHANGE", "CANCEL"])
async def test_change_or_cancel_cancels_intent(
    label: str,
    session_factory: Any,
    transport: FakeMcpTransport,
    user_id: uuid.UUID,
    db_connection: Any,
) -> None:
    service = build_service(session_factory, transport, "live")
    await propose(service, user_id)
    assert (await service.decide(user_id=user_id, label=label)).outcome == "CANCELLED"
    assert latest_intent(db_connection, user_id)["status"] == "CANCELLED"
    assert transport.calls_to("place_order") == []


# Deciding without a live intent does nothing.
@pytest.mark.anyio
async def test_decide_without_intent(
    session_factory: Any, transport: FakeMcpTransport, user_id: uuid.UUID
) -> None:
    service = build_service(session_factory, transport, "live")
    assert (await service.decide(user_id=user_id, label="CONFIRM")).outcome == "NO_INTENT"
    assert transport.calls_to("place_order") == []
