"""Real streamable HTTP MCP transport, kept behind the gateway interface."""

from __future__ import annotations

from typing import Any

from .gateway import McpCallError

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
                    payload = result.model_dump() if hasattr(result, "model_dump") else result
                    if not isinstance(payload, dict):
                        raise McpCallError(f"MCP tool {name} returned an invalid response")
                    if payload.get("isError", payload.get("is_error", False)):
                        raise McpCallError(f"MCP tool {name} failed: {_result_text(payload)}")
                    structured = payload.get("structuredContent", payload.get("structured_content"))
                    if isinstance(structured, dict):
                        return structured
                    content = payload.get("content") or []
                    for item in content:
                        text = (
                            item.get("text")
                            if isinstance(item, dict)
                            else getattr(item, "text", None)
                        )
                        if text:
                            import json
                            try:
                                decoded = json.loads(text)
                            except (TypeError, ValueError):
                                continue
                            if isinstance(decoded, dict):
                                return decoded
                    return payload


def _result_text(payload: dict[str, Any]) -> str:
    content = payload.get("content") or []
    return "; ".join(
        str(item.get("text", item)) if isinstance(item, dict) else str(item) for item in content
    ) or "unknown MCP error"
