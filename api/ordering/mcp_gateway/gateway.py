"""Policy, typing, timeout, and retry boundary for MCP calls."""

from __future__ import annotations

import asyncio
from typing import Any, Protocol

from .tool_types import READ_ONLY_TOOLS, normalize_arguments


class McpTransport(Protocol):
    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]: ...


class McpWriteBlockedError(RuntimeError):
    """Raised when a write is attempted while writes are disabled."""


class McpCallError(RuntimeError):
    """Raised when the MCP transport cannot complete a call."""


class McpGateway:
    def __init__(
        self, transport: McpTransport, writes_enabled: bool, read_timeout_s: float = 3.0
    ) -> None:
        self.transport = transport
        self.writes_enabled = writes_enabled
        self.read_timeout_s = read_timeout_s

    async def call(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if not self.writes_enabled and tool_name not in READ_ONLY_TOOLS:
            raise McpWriteBlockedError(f"MCP write tool is disabled: {tool_name}")

        normalized = normalize_arguments(tool_name, arguments)
        attempts = 2 if tool_name in READ_ONLY_TOOLS else 1
        last_error: BaseException | None = None
        for _ in range(attempts):
            try:
                if tool_name in READ_ONLY_TOOLS:
                    return await asyncio.wait_for(
                        self.transport.call_tool(tool_name, normalized), self.read_timeout_s
                    )
                return await self.transport.call_tool(tool_name, normalized)
            except BaseException as error:
                if isinstance(error, (asyncio.CancelledError, KeyboardInterrupt, SystemExit)):
                    raise
                last_error = error
        raise McpCallError(f"MCP call failed for {tool_name}") from last_error
