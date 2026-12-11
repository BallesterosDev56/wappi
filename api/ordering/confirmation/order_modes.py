from __future__ import annotations

from typing import Any


class OrderMode:
    def __init__(self, gateway: Any, store_type: str):
        self.gateway, self.store_type = gateway, store_type

    async def execute(self) -> dict[str, Any]:
        raise NotImplementedError


class DryRunMode(OrderMode):
    async def execute(self) -> dict[str, Any]:
        return {"status": "PLACED"}


class HandoffMode(OrderMode):
    async def execute(self) -> dict[str, Any]:
        response = await self.gateway.call(
            "get_manual_checkout_link", {"store_type": self.store_type}
        )
        return {
            "status": "PLACED",
            "link": response.get("data", {}).get("url") or response.get("url"),
        }


class LiveMode(OrderMode):
    async def execute(self) -> dict[str, Any]:
        response = await self.gateway.call(
            "place_order", {"confirm": True, "store_type": self.store_type}
        )
        if response.get("status") == "success":
            return {"status": "PLACED", "rappi_order_id": str(response.get("order_id"))}
        code = response.get("error_code")
        link = response.get("pay_debt_url") if code == "user_has_debt" else None
        if code and code.startswith("payment_method_"):
            fallback = await self.gateway.call(
                "get_manual_checkout_link", {"store_type": self.store_type}
            )
            link = fallback.get("data", {}).get("url") or fallback.get("url")
        return {"status": "FAILED", "error_code": code, "link": link}


def mode_for(name: str, gateway: Any, store_type: str) -> OrderMode:
    return {"dry_run": DryRunMode, "handoff": HandoffMode, "live": LiveMode}.get(name, DryRunMode)(
        gateway, store_type
    )
