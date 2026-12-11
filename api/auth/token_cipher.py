from __future__ import annotations

import base64
import os
from uuid import UUID

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class TokenCipher:
    def __init__(self, key_b64: str, key_version: int = 1) -> None:
        self.key_version = key_version
        self._key = base64.urlsafe_b64decode(key_b64 + "=" * (-len(key_b64) % 4))
        if len(self._key) not in (16, 24, 32):
            raise ValueError("TOKEN_ENCRYPTION_KEY must decode to an AES key")

    def encrypt(self, plaintext: str, user_id: UUID) -> bytes:
        nonce = os.urandom(12)
        return nonce + AESGCM(self._key).encrypt(nonce, plaintext.encode(), str(user_id).encode())

    def decrypt(self, blob: bytes, user_id: UUID) -> str:
        nonce, ciphertext = blob[:12], blob[12:]
        return AESGCM(self._key).decrypt(nonce, ciphertext, str(user_id).encode()).decode()
