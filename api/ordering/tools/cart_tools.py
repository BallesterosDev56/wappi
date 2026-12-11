from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from .catalog_refs import InvalidRefError
from .context import ToolContext, ToolResult


def _cart(response: dict[str, Any]) -> dict[str, Any]:
    return response.get("cart_data", response.get("data", {}).get("cart_data", {}))


class CartItem(BaseModel):
    product_ref: str
    units: int = Field(gt=0)


class UpdateCartArgs(BaseModel):
    items: list[CartItem]


async def _cart_result(ctx: ToolContext, response: dict[str, Any]) -> ToolResult:
    cart = _cart(response)
    total = int(cart.get("total", cart.get("total_money", {}).get("amount", 0)))
    fee = int(cart.get("delivery_fee", cart.get("delivery_fee_money", {}).get("amount", 0)))
    fits = ctx.budget is None or total <= ctx.budget
    return ToolResult(
        f"Carrito: total {total}, envío {fee}; presupuesto: {'sí' if fits else 'no'}",
        {"total": total, "delivery_fee": fee, "fits_budget": fits, "cart": cart},
    )


async def update_cart(ctx: ToolContext, args: UpdateCartArgs) -> ToolResult:
    refs = [ctx.catalog_refs.resolve_product(item.product_ref) for item in args.items]
    if not refs:
        raise InvalidRefError("cart requires products")
    first = refs[0]
    if any(p.store_id != first.store_id or p.store_type != first.store_type for p in refs[1:]):
        raise InvalidRefError("cart items must come from one store")
    await ctx.gateway.call(
        "create_shopping_cart",
        {
            "store_id": int(first.store_id),
            "products": [
                {"id": str(p.product_id), "units": item.units}
                for p, item in zip(refs, args.items, strict=True)
            ],
            "address_id": int(ctx.address_id),
            "store_type": ctx.store_type,
        },
    )
    return await _cart_result(
        ctx, await ctx.gateway.call("view_cart", {"store_type": ctx.store_type})
    )


async def view_cart(ctx: ToolContext, args: BaseModel) -> ToolResult:
    return await _cart_result(
        ctx, await ctx.gateway.call("view_cart", {"store_type": ctx.store_type})
    )
