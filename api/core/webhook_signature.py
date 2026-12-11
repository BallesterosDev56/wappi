import hashlib
import hmac

# --- CONSTANTS ----------------------------------------------------------------

SIGNATURE_PREFIX = "sha256="


# Checks a hex HMAC-SHA256 signature over the exact raw body, in constant time.
def is_valid_signature(secret: str, raw_body: bytes, signature_header: str | None) -> bool:
    # 1. No header means unsigned traffic, which is never valid.
    if not signature_header:
        return False
    # 2. Kapso sends bare hex, but Meta style "sha256=<hex>" is tolerated so both senders work.
    received_signature = signature_header.removeprefix(SIGNATURE_PREFIX).strip().lower()
    # 3. Sign the raw bytes: re-serialized JSON can differ in spacing, key order or escaping.
    expected_signature = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    # 4. compare_digest avoids leaking how many leading characters matched.
    return hmac.compare_digest(received_signature, expected_signature)
