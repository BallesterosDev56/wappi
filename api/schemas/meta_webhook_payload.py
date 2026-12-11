from pydantic import BaseModel, ConfigDict, Field

# --- MODELS -------------------------------------------------------------------
# Meta changes payloads often, so every field is optional and unknown fields are ignored.


# Base for all Meta payload models: ignore what we do not use instead of failing on it.
class MetaPayloadModel(BaseModel):
    model_config = ConfigDict(extra="ignore")


# Text body of a text message.
class MetaText(MetaPayloadModel):
    body: str | None = None


# The row a user tapped in an interactive list.
class MetaListReply(MetaPayloadModel):
    id: str | None = None
    title: str | None = None


# Interactive reply payload; "list_reply" is set when the user tapped a list row.
class MetaInteractive(MetaPayloadModel):
    type: str | None = None
    list_reply: MetaListReply | None = None


# One inbound message; "from" is a Python keyword, so it is read through an alias.
class MetaMessage(MetaPayloadModel):
    id: str | None = None
    sender_phone: str | None = Field(default=None, alias="from")
    sender_user_id: str | None = Field(default=None, alias="from_user_id")
    timestamp: str | None = None
    type: str | None = None
    text: MetaText | None = None
    interactive: MetaInteractive | None = None


# One delivery status update of a message we sent (sent, delivered, read, failed).
class MetaStatus(MetaPayloadModel):
    id: str | None = None
    status: str | None = None
    recipient_id: str | None = None
    timestamp: str | None = None


# Which of our WhatsApp numbers received the event.
class MetaMetadata(MetaPayloadModel):
    phone_number_id: str | None = None


# The useful part of a change: who we are, the messages and the statuses.
class MetaChangeValue(MetaPayloadModel):
    metadata: MetaMetadata | None = None
    messages: list[MetaMessage] = Field(default_factory=list)
    statuses: list[MetaStatus] = Field(default_factory=list)


# One change inside an entry; "field" tells what kind of change it is (we care about "messages").
class MetaChange(MetaPayloadModel):
    field: str | None = None
    value: MetaChangeValue | None = None


# One WhatsApp Business Account entry.
class MetaEntry(MetaPayloadModel):
    changes: list[MetaChange] = Field(default_factory=list)


# The whole body Meta posts (and Kapso forwards untouched for "meta" webhooks).
class MetaWebhookPayload(MetaPayloadModel):
    object: str | None = None
    entry: list[MetaEntry] = Field(default_factory=list)
