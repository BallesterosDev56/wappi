import re
from typing import Any

from langfuse import Langfuse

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
def mask_otel_spans(*, data: Any, **kwargs: Any) -> Any:
    if isinstance(data, str):
        return mask_text(data)
    if isinstance(data, dict):
        return {key: mask_otel_spans(data=value) for key, value in data.items()}
    if isinstance(data, list):
        return [mask_otel_spans(data=item) for item in data]
    if isinstance(data, tuple):
        return tuple(mask_otel_spans(data=item) for item in data)
    return data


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
