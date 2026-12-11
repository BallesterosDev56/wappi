from dataclasses import dataclass

# --- MODELS -------------------------------------------------------------------


# Base of every event we hand to workers; subclasses say how to dedupe and how to order them.
@dataclass(frozen=True)
class WebhookEvent:
    # Same key = same event, so retries from Meta or Kapso never run twice.
    @property
    def dedupe_key(self) -> str:
        raise NotImplementedError

    # Events with the same ordering key run one after another; different keys run in parallel.
    @property
    def ordering_key(self) -> str:
        raise NotImplementedError


# A user wrote to us; identified by the WhatsApp message id (wamid).
@dataclass(frozen=True)
class InboundMessageEvent(WebhookEvent):
    message_id: str
    sender_id: str
    phone_number_id: str | None
    message_type: str
    text: str | None
    timestamp: str | None

    @property
    def dedupe_key(self) -> str:
        return f"message:{self.message_id}"

    @property
    def ordering_key(self) -> str:
        return self.sender_id


# Delivery update of a message we sent; one message gets several (sent, delivered, read).
@dataclass(frozen=True)
class MessageStatusEvent(WebhookEvent):
    message_id: str
    status: str
    recipient_id: str
    timestamp: str | None

    @property
    def dedupe_key(self) -> str:
        return f"status:{self.message_id}:{self.status}"

    @property
    def ordering_key(self) -> str:
        return self.recipient_id
