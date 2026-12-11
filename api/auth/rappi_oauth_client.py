# ruff: noqa: E501
from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx

AUTHORIZE_ENDPOINT = "https://web.rappi.com.co/oauth/authorize"
TOKEN_ENDPOINT = "https://services.rappi.com/api/rocket/oauth2/openid/token"
REDIRECT_URI = "http://127.0.0.1:8765/callback"


@dataclass(frozen=True)
class TokenSet:
    access_token: str
    refresh_token: str
    expires_in: int


class InvalidGrantError(Exception):
    pass


class RappiOAuthClient:
    def __init__(self, client_id: str, http_client: httpx.AsyncClient) -> None:
        self.client_id = client_id
        self.http_client = http_client

    def authorize_url(self, state: str, code_challenge: str) -> str:
        return AUTHORIZE_ENDPOINT + "?" + urlencode({
            "client_id": self.client_id, "response_type": "code", "redirect_uri": REDIRECT_URI,
            "scope": "basic all", "state": state, "code_challenge": code_challenge,
            "code_challenge_method": "S256", "resource": "https://mcp.rappi.com/mcp",
        })

    async def _token(self, form: dict[str, str]) -> TokenSet:
        response = await self.http_client.post(TOKEN_ENDPOINT, data={"client_id": self.client_id, **form})
        if response.status_code == 400 and response.json().get("error") == "invalid_grant":
            raise InvalidGrantError
        response.raise_for_status()
        body = response.json()
        return TokenSet(body["access_token"], body["refresh_token"], int(body["expires_in"]))

    async def exchange_code(self, code: str, code_verifier: str) -> TokenSet:
        return await self._token({"grant_type": "authorization_code", "code": code,
                                  "redirect_uri": REDIRECT_URI, "code_verifier": code_verifier})

    async def refresh(self, refresh_token: str) -> TokenSet:
        return await self._token({"grant_type": "refresh_token", "refresh_token": refresh_token})


def code_challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
