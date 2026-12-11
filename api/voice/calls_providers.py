from collections.abc import Callable
from dataclasses import dataclass

import httpx

from api.core.settings import Settings
from api.voice.calls_client import CallsClient, KapsoCallsClient
from api.voice.meta_calls_client import MetaCallsClient

# --- MODELS -------------------------------------------------------------------


# A ready calls client plus the WhatsApp number whose call webhooks it answers.
@dataclass(frozen=True)
class CallsBinding:
    client: CallsClient
    phone_number_id: str


# How one WhatsApp provider answers calls: the env var it needs and how to build its client.
@dataclass(frozen=True)
class CallsProvider:
    credential_name: str
    build: Callable[[Settings, httpx.AsyncClient], CallsBinding | None]


# --- BUILDERS -----------------------------------------------------------------


# Kapso calls client, or None without an API key (same rule the receiver always had).
def build_kapso_calls(settings: Settings, http_client: httpx.AsyncClient) -> CallsBinding | None:
    if settings.KAPSO_API_KEY is None:
        return None
    client = KapsoCallsClient(
        settings.KAPSO_API_KEY.get_secret_value(), settings.KAPSO_PHONE_NUMBER_ID, http_client
    )
    return CallsBinding(client, settings.KAPSO_PHONE_NUMBER_ID)


# Meta Graph calls client, or None unless both the token and the phone number id are set.
def build_meta_calls(settings: Settings, http_client: httpx.AsyncClient) -> CallsBinding | None:
    # 1. Without a number id the URL would be broken and no webhook would ever match it.
    phone_number_id = settings.META_PHONE_NUMBER_ID.strip()
    if settings.META_GRAPH_ACCESS_TOKEN is None or not phone_number_id:
        return None
    client = MetaCallsClient(
        settings.META_GRAPH_ACCESS_TOKEN.get_secret_value(),
        phone_number_id,
        settings.META_GRAPH_VERSION,
        http_client,
    )
    return CallsBinding(client, phone_number_id)


# --- REGISTRY -----------------------------------------------------------------

# Adding a provider means adding one entry here, never another branch in the wiring.
CALLS_PROVIDERS: dict[str, CallsProvider] = {
    "kapso": CallsProvider("KAPSO_API_KEY", build_kapso_calls),
    "meta": CallsProvider("META_GRAPH_ACCESS_TOKEN", build_meta_calls),
}


# The calls provider WHATSAPP_PROVIDER selects (Settings already limits it to known names).
def selected_calls_provider(settings: Settings) -> CallsProvider:
    return CALLS_PROVIDERS[settings.WHATSAPP_PROVIDER]


# The calls client and number for the selected provider, or None when it is not configured.
def build_calls_binding(
    settings: Settings, http_client: httpx.AsyncClient
) -> CallsBinding | None:
    return selected_calls_provider(settings).build(settings, http_client)
