"""Real streamable HTTP MCP transport, kept behind the gateway interface."""

from __future__ import annotations

from typing import Any

USER_AGENT = "wappi/0.1"


def build_mcp_headers(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}", "User-Agent": USER_AGENT}


class StreamableHttpTransport:
    def __init__(self, endpoint: str, access_token: str) -> None:
        self.endpoint = endpoint
        self.headers = build_mcp_headers(access_token)

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        from mcp import ClientSession
        from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

        async with create_mcp_http_client(headers=self.headers) as http_client:
            async with streamable_http_client(self.endpoint, http_client=http_client) as streams:
                read_stream, write_stream, _ = streams
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    result = await session.call_tool(name, arguments)
                    if hasattr(result, "model_dump"):
                        return result.model_dump()
                    return result
