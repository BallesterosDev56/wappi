from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from .cart_tools import UpdateCartArgs, update_cart, view_cart
from .catalog_tools import (
    FindFoodArgs,
    ProductOptionsArgs,
    StoreMenuArgs,
    find_food,
    get_product_options,
    get_store_menu,
)
from .profile_tools import (
    PreferenceArgs,
    reorder_usual,
    request_order_confirmation,
    save_preference,
)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_schema: type[BaseModel]
    run: Callable[[Any, BaseModel], Awaitable[Any]]


class EmptyArgs(BaseModel):
    pass


LLM_TOOLS = {
    "find_food": ToolSpec(
        "find_food",
        "Busca comida que entrega ahora y recomienda hasta 3 opciones, que el usuario ve como "
        "tarjetas. query: solo el plato, producto, cocina o tienda (sin precio, ocasión ni "
        "ubicación). La respuesta separa las opciones que coinciden con lo pedido de las de "
        "relleno.",
        FindFoodArgs,
        find_food,
    ),
    "get_store_menu": ToolSpec(
        "get_store_menu", "Muestra el menú de una tienda.", StoreMenuArgs, get_store_menu
    ),
    "get_product_options": ToolSpec(
        "get_product_options",
        "Muestra opciones obligatorias de un producto.",
        ProductOptionsArgs,
        get_product_options,
    ),
    "update_cart": ToolSpec(
        "update_cart", "Crea o actualiza el carrito.", UpdateCartArgs, update_cart
    ),
    "view_cart": ToolSpec("view_cart", "Muestra el carrito y sus totales.", EmptyArgs, view_cart),
    "reorder_usual": ToolSpec("reorder_usual", "Revisa lo de siempre.", EmptyArgs, reorder_usual),
    "save_preference": ToolSpec(
        "save_preference",
        "Guarda una preferencia duradera (gusto, alergia, dieta, presupuesto) confirmada.",
        PreferenceArgs,
        save_preference,
    ),
    "request_order_confirmation": ToolSpec(
        "request_order_confirmation",
        "Solicita confirmación sin cobrar.",
        EmptyArgs,
        request_order_confirmation,
    ),
}
