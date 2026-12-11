import pytest

from tests.acceptance.fakes import FAKE_ACCESS_TOKEN, WHOAMI_RESPONSE, FakeMcpTransport

pytestmark = pytest.mark.anyio

# --- CONSTANTS ----------------------------------------------------------------

WRITE_TOOLS = (
    "create_shopping_cart",
    "add_products_to_cart",
    "place_order",
    "add_user_preference",
    "set_country",
    "create_user_address",
    "remove_user_preference",
)
READ_TOOLS = (
    "whoami",
    "get_user_addresses",
    "get_user_preferences",
    "get_user_payment_methods",
    "get_order_history",
    "get_stores_categories",
    "get_user_restaurant_stores",
    "get_favorite_restaurants",
    "search_stores_products_available",
    "get_restaurant_store_products",
    "get_restaurant_product_details",
    "view_cart",
    "get_active_orders",
    "get_order_status",
)
FAST_TIMEOUT_S = 0.05
SLOW_ANSWER_S = 0.5


# --- HELPERS ------------------------------------------------------------------


# A gateway over the fake transport with the given write switch.
def build_gateway(transport: FakeMcpTransport, writes_enabled: bool, **kwargs: float):
    from api.ordering.mcp_gateway import McpGateway

    return McpGateway(transport=transport, writes_enabled=writes_enabled, **kwargs)


# --- TESTS: READ-ONLY LIST ----------------------------------------------------


# The read-only list holds every read tool and none of the state-changing ones.
def test_read_only_list_has_reads_and_no_writes() -> None:
    from api.ordering.mcp_gateway import READ_ONLY_TOOLS

    assert set(READ_TOOLS) <= set(READ_ONLY_TOOLS)
    assert not set(WRITE_TOOLS) & set(READ_ONLY_TOOLS)


# With writes off, any tool outside the read list is refused before touching the transport.
@pytest.mark.parametrize("tool_name", WRITE_TOOLS)
async def test_writes_disabled_blocks_every_non_read_tool(tool_name: str) -> None:
    from api.ordering.mcp_gateway import McpWriteBlockedError

    transport = FakeMcpTransport()
    gateway = build_gateway(transport, writes_enabled=False)
    with pytest.raises(McpWriteBlockedError):
        await gateway.call(tool_name, {"store_type": "restaurant"})
    assert transport.calls == []


# With writes off, reads still go through.
async def test_writes_disabled_still_allows_reads() -> None:
    transport = FakeMcpTransport()
    gateway = build_gateway(transport, writes_enabled=False)
    assert await gateway.call("whoami", {}) == WHOAMI_RESPONSE


# With writes on, a cart write reaches the transport.
async def test_writes_enabled_allows_cart_writes() -> None:
    transport = FakeMcpTransport()
    gateway = build_gateway(transport, writes_enabled=True)
    await gateway.call(
        "create_shopping_cart",
        {"store_id": 900001, "products": [], "address_id": 5551, "store_type": "restaurant"},
    )
    assert len(transport.calls_to("create_shopping_cart")) == 1


# --- TESTS: TYPES AND USER ID -------------------------------------------------


# Search wants numeric lat/lng and an integer store_id.
async def test_search_coerces_numbers() -> None:
    transport = FakeMcpTransport()
    gateway = build_gateway(transport, writes_enabled=False)
    await gateway.call(
        "search_stores_products_available",
        {"query": "picante", "lat": "4.6712", "lng": "-74.0551", "store_id": "900001"},
    )
    sent = transport.calls_to("search_stores_products_available")[0]
    assert sent["lat"] == 4.6712 and isinstance(sent["lat"], float)
    assert sent["lng"] == -74.0551 and isinstance(sent["lng"], float)
    assert sent["store_id"] == 900001 and isinstance(sent["store_id"], int)


# Cart tools want integer store_id and address_id.
async def test_cart_coerces_ids_to_int() -> None:
    transport = FakeMcpTransport()
    gateway = build_gateway(transport, writes_enabled=True)
    await gateway.call(
        "create_shopping_cart",
        {
            "store_id": "900001",
            "address_id": "5551",
            "products": [{"id": "p-1001", "units": 1}],
            "store_type": "restaurant",
        },
    )
    sent = transport.calls_to("create_shopping_cart")[0]
    assert sent["store_id"] == 900001 and isinstance(sent["store_id"], int)
    assert sent["address_id"] == 5551 and isinstance(sent["address_id"], int)


# Menu and product tools want everything as text, coordinates included.
async def test_product_tools_coerce_ids_and_coordinates_to_text() -> None:
    transport = FakeMcpTransport()
    gateway = build_gateway(transport, writes_enabled=False)
    await gateway.call(
        "get_restaurant_store_products", {"store_id": 900001, "lat": 4.6712, "lng": -74.0551}
    )
    await gateway.call(
        "get_restaurant_product_details",
        {"store_id": 900001, "product_id": 1004, "lat": 4.6712, "lng": -74.0551},
    )
    menu = transport.calls_to("get_restaurant_store_products")[0]
    details = transport.calls_to("get_restaurant_product_details")[0]
    assert menu == {"store_id": "900001", "lat": "4.6712", "lng": "-74.0551"}
    assert details["store_id"] == "900001" and details["product_id"] == "1004"
    assert details["lat"] == "4.6712" and details["lng"] == "-74.0551"


# user_id never leaves the gateway, whatever the caller passes.
@pytest.mark.parametrize("tool_name", ["whoami", "view_cart", "get_order_history"])
async def test_user_id_is_never_sent(tool_name: str) -> None:
    transport = FakeMcpTransport()
    gateway = build_gateway(transport, writes_enabled=False)
    await gateway.call(tool_name, {"user_id": 987654321, "store_type": "restaurant"})
    assert "user_id" not in transport.calls_to(tool_name)[0]


# Every request carries the bearer token and the wappi User-Agent.
def test_mcp_headers_carry_token_and_user_agent() -> None:
    from api.ordering.mcp_gateway import USER_AGENT, build_mcp_headers

    headers = build_mcp_headers(FAKE_ACCESS_TOKEN)
    assert USER_AGENT == "wappi/0.1"
    assert headers["User-Agent"] == "wappi/0.1"
    assert headers["Authorization"] == f"Bearer {FAKE_ACCESS_TOKEN}"


# --- TESTS: TIMEOUTS AND RETRIES ----------------------------------------------


# A read that fails once is retried once and the second answer is returned.
async def test_read_is_retried_once() -> None:
    transport = FakeMcpTransport()
    transport.queue_responses("whoami", [RuntimeError("network blip"), WHOAMI_RESPONSE])
    gateway = build_gateway(transport, writes_enabled=False)
    assert await gateway.call("whoami", {}) == WHOAMI_RESPONSE
    assert len(transport.calls_to("whoami")) == 2


# A read slower than the timeout is tried twice and then fails with McpCallError.
async def test_read_times_out_after_one_retry() -> None:
    from api.ordering.mcp_gateway import McpCallError

    transport = FakeMcpTransport()
    transport.set_delay("whoami", SLOW_ANSWER_S)
    gateway = build_gateway(transport, writes_enabled=False, read_timeout_s=FAST_TIMEOUT_S)
    with pytest.raises(McpCallError):
        await gateway.call("whoami", {})
    assert len(transport.calls_to("whoami")) == 2


# The default read timeout is the SPEC's 3 seconds.
def test_default_read_timeout_is_three_seconds() -> None:
    gateway = build_gateway(FakeMcpTransport(), writes_enabled=False)
    assert gateway.read_timeout_s == 3.0


# A failing write is never retried on its own.
@pytest.mark.parametrize("tool_name", ["add_products_to_cart", "place_order"])
async def test_writes_are_never_retried(tool_name: str) -> None:
    from api.ordering.mcp_gateway import McpCallError

    transport = FakeMcpTransport()
    transport.set_response(tool_name, RuntimeError("upstream 502"))
    gateway = build_gateway(transport, writes_enabled=True)
    with pytest.raises(McpCallError):
        await gateway.call(tool_name, {"store_type": "restaurant", "confirm": True})
    assert len(transport.calls_to(tool_name)) == 1
