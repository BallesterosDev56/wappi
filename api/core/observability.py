import re
from typing import Any

from langfuse import Langfuse
from langfuse.langchain import CallbackHandler
from langfuse.types import MaskOtelSpansParams, MaskOtelSpansResult, OtelSpanPatch

# --- CONSTANTS ----------------------------------------------------------------

REDACTED = "[REDACTED]"
SAMPLE_RATE = 1.0
# Order matters: bearer/oauth/email first so the digit patterns never see their pieces.
BEARER_PATTERN = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")
OAUTH_PARAM_PATTERN = re.compile(r"(?i)\b(code|state)=[^&\s\"']+")
EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# 13-19 digits with optional single spaces or dashes between them (cards).
CARD_PATTERN = re.compile(r"(?<![\w$.])\d(?:[ -]?\d){12,18}(?![\w])")
# Optional +57, then 10-13 digits with optional spaces (phones).
PHONE_PATTERN = re.compile(r"(?<![\w$.])\+?(?:57)?[ ]?\d(?:[ ]?\d){9,12}(?![\w])")


# --- HELPERS ------------------------------------------------------------------


# Hides personal data inside one string, leaving normal business text untouched.
def mask_text(text: str) -> str:
    # 1. Tokens and OAuth params go first because they can contain long digit runs.
    masked = BEARER_PATTERN.sub(f"Bearer {REDACTED}", text)
    masked = OAUTH_PARAM_PATTERN.sub(lambda match: f"{match.group(1)}={REDACTED}", masked)
    masked = EMAIL_PATTERN.sub(REDACTED, masked)
    # 2. Cards before phones: a 16-digit card would otherwise be partly eaten by the phone rule.
    masked = CARD_PATTERN.sub(REDACTED, masked)
    return PHONE_PATTERN.sub(REDACTED, masked)


# --- MASKING ------------------------------------------------------------------


# Langfuse mask hook: walks str/dict/list/tuple span payloads and hides personal data.
_MISSING = object()


def _mask_nested_data(data: Any) -> Any:
    if isinstance(data, str):
        return mask_text(data)
    if isinstance(data, dict):
        return {key: _mask_nested_data(value) for key, value in data.items()}
    if isinstance(data, list):
        return [_mask_nested_data(item) for item in data]
    if isinstance(data, tuple):
        return tuple(_mask_nested_data(item) for item in data)
    return data


def mask_otel_spans(
    *, params: MaskOtelSpansParams | None = None, data: Any = _MISSING, **kwargs: Any
) -> MaskOtelSpansResult | Any:
    """Redact common secrets in SDK span attributes before Langfuse exports them.

    The `data` branch preserves compatibility with the helper's previous direct callers;
    Langfuse 5.3 invokes the hook with an OpenTelemetry `params` batch.
    """
    if data is not _MISSING:
        return _mask_nested_data(data)
    if params is None:
        return None

    patches = {}
    for identifier, span in params.spans.items():
        updates = {}
        for key, value in span.attributes.items():
            if isinstance(value, str):
                masked = mask_text(value)
                if masked != value:
                    updates[key] = masked
            elif isinstance(value, (tuple, list)) and all(
                isinstance(item, str) for item in value
            ):
                masked = tuple(mask_text(item) for item in value)
                if masked != value:
                    updates[key] = masked
        if updates:
            patches[identifier] = OtelSpanPatch(set_attributes=updates)
    return MaskOtelSpansResult(span_patches=patches)


# --- CLIENT -------------------------------------------------------------------


# Builds the Langfuse client with masking on and every trace sampled; no network until a span ends.
def build_langfuse_client(*, public_key: str, secret_key: str, host: str) -> Langfuse:
    return Langfuse(
        public_key=public_key,
        secret_key=secret_key,
        base_url=host,
        sample_rate=SAMPLE_RATE,
        mask_otel_spans=mask_otel_spans,
    )


def build_langfuse_callback_handler(*, public_key: str, trace_id: str) -> CallbackHandler:
    """Attach a LangChain/LangGraph turn to the request trace id when it is valid."""
    trace_context = {"trace_id": trace_id} if re.fullmatch(r"[0-9a-f]{32}", trace_id) else None
    return CallbackHandler(public_key=public_key, trace_context=trace_context)
