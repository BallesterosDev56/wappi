from __future__ import annotations

from pydantic import BaseModel

from .context import ToolContext, ToolResult


class PreferenceArgs(BaseModel):
    key: str
    value: str


async def reorder_usual(ctx: ToolContext, args: BaseModel) -> ToolResult:
    history = await ctx.gateway.call("get_order_history", {})
    orders = history.get("orders", history.get("data", {}).get("orders", []))
    if not orders:
        return ToolResult("No hay historial; puedo recomendarte algo.", {"usual": None})
    return ToolResult("Puedo recomendarte algo de tus pedidos anteriores.", {"usual": None})


async def save_preference(ctx: ToolContext, args: PreferenceArgs) -> ToolResult:
    response = await ctx.gateway.call("add_user_preference", {"key": args.key, "value": args.value})
    return ToolResult("Preferencia guardada.", {"status": response.get("status", "success")})


async def request_order_confirmation(ctx: ToolContext, args: BaseModel) -> ToolResult:
    outcome = await ctx.confirmation.propose(
        user_id=ctx.user_id,
        channel="whatsapp",
        store_type=ctx.store_type,
        address_id=ctx.address_id,
    )
    value = getattr(
        outcome, "outcome", outcome.get("outcome") if isinstance(outcome, dict) else None
    )
    return ToolResult(f"Confirmación: {value}", {"outcome": value})
