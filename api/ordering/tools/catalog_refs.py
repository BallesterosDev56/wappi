from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


class InvalidRefError(ValueError):
    pass


@dataclass(frozen=True)
class StoreRef:
    store_id: Any
    store_type: str


@dataclass(frozen=True)
class ProductRef:
    product_id: Any
    store_id: Any
    store_type: str
    price: int


@dataclass(frozen=True)
class AddressRef:
    address_id: Any
    label: str


class CatalogRefs:
    def __init__(self) -> None:
        self._stores: dict[str, StoreRef] = {}
        self._products: dict[str, ProductRef] = {}
        self._addresses: dict[str, AddressRef] = {}

    def _next(self, values: dict[str, Any], prefix: str) -> str:
        ref = f"{prefix}{len(values) + 1}"
        while ref in values:
            ref = f"{prefix}{len(values) + 2}"
        return ref

    def add_store(self, store_id: Any, store_type: str) -> str:
        for ref, store in self._stores.items():
            if store.store_id == store_id and store.store_type == store_type:
                return ref
        ref = self._next(self._stores, "s")
        self._stores[ref] = StoreRef(store_id, store_type)
        return ref

    def add_product(self, product_id: Any, store_id: Any, store_type: str, price: int) -> str:
        ref = self._next(self._products, "p")
        self._products[ref] = ProductRef(product_id, store_id, store_type, price)
        return ref

    def add_address(self, address_id: Any, label: str) -> str:
        ref = self._next(self._addresses, "a")
        self._addresses[ref] = AddressRef(address_id, label)
        return ref

    def resolve_store(self, ref: str) -> StoreRef:
        if ref not in self._stores:
            raise InvalidRefError(f"invalid store ref: {ref}")
        return self._stores[ref]

    def resolve_product(self, ref: str) -> ProductRef:
        if ref not in self._products:
            raise InvalidRefError(f"invalid product ref: {ref}")
        return self._products[ref]

    def resolve_address(self, ref: str) -> AddressRef:
        if ref not in self._addresses:
            raise InvalidRefError(f"invalid address ref: {ref}")
        return self._addresses[ref]

    def to_dict(self) -> dict[str, Any]:
        return {
            "stores": {k: asdict(v) for k, v in self._stores.items()},
            "products": {k: asdict(v) for k, v in self._products.items()},
            "addresses": {k: asdict(v) for k, v in self._addresses.items()},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CatalogRefs:
        result = cls()
        result._stores = {k: StoreRef(**v) for k, v in data.get("stores", {}).items()}
        result._products = {k: ProductRef(**v) for k, v in data.get("products", {}).items()}
        result._addresses = {k: AddressRef(**v) for k, v in data.get("addresses", {}).items()}
        return result
