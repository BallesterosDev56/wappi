from typing import Literal

from pydantic import BaseModel

# --- MODELS -------------------------------------------------------------------


# Plain text message.
class Text(BaseModel):
    body: str


# One recommendation card (store, product, price and a short reason).
class OptionCard(BaseModel):
    ref: str
    image_url: str | None = None
    store_name: str
    product_name: str
    price: int
    currency: str
    eta: str | None = None
    rating: float | None = None
    reason: str | None = None


# One selectable row of a choice list.
class ChoiceRow(BaseModel):
    ref: str
    title: str
    description: str = ""


# A list of options or saved addresses the user picks from.
class ChoiceList(BaseModel):
    kind: Literal["opt", "addr"]
    body: str
    rows: list[ChoiceRow]


# One product line of the order summary.
class SummaryLine(BaseModel):
    name: str
    units: int
    price: int


# Exact order recap shown before the user confirms.
class OrderSummary(BaseModel):
    store_name: str
    lines: list[SummaryLine]
    delivery_fee: int
    total: int
    currency: str
    address_label: str
    payment_note: str


# A link returned by a tool, shown as is.
class Link(BaseModel):
    label: str
    url: str


# Everything the agent wants to send in one turn, independent of the channel.
class OutboundMessage(BaseModel):
    parts: list[Text | OptionCard | ChoiceList | OrderSummary | Link]
