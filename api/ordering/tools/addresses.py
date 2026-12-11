from typing import Any


# Reads the coordinates of the chosen address from the MCP, so they never live in the state.
async def read_address_coordinates(gateway: Any, address_id: Any) -> tuple[Any, Any]:
    if address_id is None:
        return None, None
    answer = await gateway.call("get_user_addresses", {})
    for address in answer.get("addresses") or (answer.get("data") or {}).get("addresses") or []:
        if address.get("id") == address_id:
            return address.get("lat"), address.get("lng")
    return None, None
