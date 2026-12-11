from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from .classifier import ConfirmationLabel
from .order_modes import mode_for


@dataclass
class Proposal:
    outcome: str
    link: str | None = None
    intent_id: UUID | None = None
    total: int | None = None
    store_name: str | None = None
    lines: list[Any] | None = None
    delivery_fee: int | None = None
    currency: str | None = None


@dataclass
class Decision:
    outcome: str
    link: str | None = None
    intent_id: UUID | None = None
    rappi_order_id: str | None = None


def _cart(data: dict[str, Any]) -> dict[str, Any]:
    return data.get("cart_data", data.get("data", {}).get("cart_data", {}))


def _hash(cart: dict[str, Any]) -> str:
    lines = cart.get("products_summary", [])
    return hashlib.sha256(
        json.dumps([(x.get("product_id"), x.get("units")) for x in lines], sort_keys=True).encode()
    ).hexdigest()


def _link(data: dict[str, Any]) -> str | None:
    return data.get("data", {}).get("url") or data.get("url")


class OrderConfirmationService:
    def __init__(
        self, *, intents: Any, gateway: Any, order_mode: str, max_total: int, max_per_day: int
    ):
        self.intents, self.gateway, self.order_mode = intents, gateway, order_mode
        self.max_total, self.max_per_day = max_total, max_per_day

    async def propose(
        self, *, user_id: UUID, channel: str, store_type: str, address_id: int
    ) -> Proposal:
        """Persist a three-minute proposal containing the cart hash and total to confirm."""
        response = await self.gateway.call("view_cart", {"store_type": store_type})
        cart = _cart(response)
        minimum = cart.get("minimum_order")
        if minimum:
            return Proposal("BELOW_MINIMUM")
        total = int(cart.get("total", cart.get("total_money", {}).get("amount", 0)))
        if self.order_mode == "live":
            methods = await self.gateway.call(
                "get_user_payment_methods", {"store_type": store_type, "default_only": True}
            )
            if not methods.get("payment_methods") and not methods.get("data", {}).get(
                "payment_methods"
            ):
                link = _link(
                    await self.gateway.call("get_add_card_link", {"store_type": store_type})
                )
                return Proposal("NEEDS_PAYMENT_METHOD", link=link)
            if total > self.max_total:
                return Proposal("OVER_LIMIT")
            if await self.intents.count_live_today(user_id) >= self.max_per_day:
                return Proposal("DAILY_LIMIT")
        intent = await self.intents.create_pending(
            user_id=user_id,
            channel=channel,
            order_mode=self.order_mode,
            cart_hash=_hash(cart),
            store_id=int(cart.get("store_id", 0)),
            store_type=store_type,
            total_minor=total * 100,
            currency=cart.get("total_money", {}).get("currency", "COP"),
            address_id=address_id,
            expires_at=datetime.now(UTC) + timedelta(minutes=3),
        )
        return Proposal(
            "PENDING",
            intent_id=intent.id,
            total=total,
            store_name=cart.get("store_name"),
            lines=cart.get("products_summary", []),
            delivery_fee=cart.get("delivery_fee"),
            currency=cart.get("total_money", {}).get("currency", "COP"),
        )

    async def decide(self, *, user_id: UUID, label: ConfirmationLabel | str) -> Decision:
        """Expire/cancel as needed; place_order requires confirmation and revalidation."""
        intent = await self.intents.get_live_intent(user_id)
        if not intent:
            return Decision("NO_INTENT")
        if (
            intent.status == "PENDING"
            and intent.expires_at
            and intent.expires_at <= datetime.now(UTC)
        ):
            await self.intents.expire(intent.id)
            return Decision("EXPIRED", intent_id=intent.id)
        label = ConfirmationLabel(label)
        if label in (ConfirmationLabel.CHANGE, ConfirmationLabel.CANCEL):
            await self.intents.cancel(intent.id)
            return Decision("CANCELLED", intent_id=intent.id)
        if label == ConfirmationLabel.UNCLEAR:
            count = await self.intents.increment_unclear(intent.id)
            if count >= 2:
                await self.intents.cancel(intent.id)
                return Decision("CANCELLED", intent_id=intent.id)
            return Decision("REPEAT_QUESTION", intent_id=intent.id)
        cart = _cart(await self.gateway.call("view_cart", {"store_type": intent.store_type}))
        total = int(cart.get("total", cart.get("total_money", {}).get("amount", 0)))
        if total * 100 != intent.total_minor or _hash(cart) != intent.cart_hash:
            await self.intents.cancel(intent.id)
            return Decision("CART_CHANGED", intent_id=intent.id)
        claimed = await self.intents.claim_pending(user_id)
        if not claimed:
            return Decision("ALREADY_HANDLED", intent_id=intent.id)
        result = await mode_for(self.order_mode, self.gateway, intent.store_type).execute()
        await self.intents.close(
            claimed.id,
            result["status"],
            rappi_order_id=result.get("rappi_order_id"),
            error_code=result.get("error_code"),
        )
        return Decision(
            result["status"],
            link=result.get("link"),
            intent_id=claimed.id,
            rappi_order_id=result.get("rappi_order_id"),
        )
