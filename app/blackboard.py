"""Local Blackboard MCP connection for a single delivery run."""

import json
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent

BUNDLE = Path(__file__).resolve().parents[1] / "vendor" / "blackboard" / "index.mjs"
EXPECTED_TOOLS = {
    "bb_open", "bb_record", "bb_packet", "bb_links", "bb_check", "bb_export"
}


class BlackboardError(RuntimeError):
    """The server rejected the request or returned an unexpected response."""


class Blackboard:
    def __init__(self, session: ClientSession, board_id: str):
        self.session = session
        self.board_id = board_id

    async def _call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = await self.session.call_tool(tool, arguments)
        if len(result.content) != 1 or not isinstance(result.content[0], TextContent):
            raise BlackboardError(f"{tool} returned an unexpected content format")
        try:
            payload = json.loads(result.content[0].text)
        except json.JSONDecodeError as error:
            raise BlackboardError(f"{tool} returned invalid JSON") from error
        if not isinstance(payload, dict):
            raise BlackboardError(f"{tool} returned an unexpected JSON value")
        if result.isError or payload.get("ok") is not True:
            raise BlackboardError(f"{tool} failed: {payload.get('error', 'unknown error')}")
        return payload

    async def open(self, task: str) -> dict[str, Any]:
        return await self._call("bb_open", {"id": self.board_id, "task": task})

    def for_board(self, board_id: str) -> "Blackboard":
        return Blackboard(self.session, board_id)

    async def list_boards(self) -> list[dict[str, Any]]:
        return (await self._call("bb_open", {"mode": "list"}))["boards"]

    async def export(self) -> dict[str, Any]:
        return await self._call("bb_export", {"blackboard_id": self.board_id})

    async def record(
        self,
        *,
        key: str,
        record_type: str,
        content: dict[str, Any],
        provenance: dict[str, str] | None = None,
        closure_basis: list[str] | None = None,
    ) -> dict[str, Any]:
        fields = {
            "blackboard_id": self.board_id,
            "idempotency_key": key,
            "type": record_type,
            "content": json.dumps(content, sort_keys=True, ensure_ascii=False, allow_nan=False),
        }
        if provenance is not None:
            fields["provenance"] = provenance
        if closure_basis is not None:
            fields["closure_basis"] = closure_basis
        return await self._call("bb_record", fields)

    async def withdraw(self, *, key: str, record_id: str) -> dict[str, Any]:
        return await self._call("bb_record", {
            "blackboard_id": self.board_id,
            "idempotency_key": key,
            "action": "withdraw",
            "record_id": record_id,
        })

    async def review_action(
        self, *, key: str, action: Literal["challenge", "resolve"], record_id: str,
        content: dict[str, Any],
    ) -> dict[str, Any]:
        return await self._call("bb_record", {
            "blackboard_id": self.board_id,
            "idempotency_key": key,
            "action": action,
            "record_id": record_id,
            "content": json.dumps(content, sort_keys=True, ensure_ascii=False, allow_nan=False),
        })

    async def packet(self) -> dict[str, Any]:
        return await self._call("bb_packet", {"blackboard_id": self.board_id})


@asynccontextmanager
async def connect_blackboard(storage_dir: Path, board_id: str) -> AsyncIterator[Blackboard]:
    """Start a local server and close its process when the session ends."""
    node = shutil.which("node")
    if not node:
        raise BlackboardError("Node.js 18 or newer is required on PATH")
    if not BUNDLE.is_file():
        raise BlackboardError(f"Missing Blackboard bundle: {BUNDLE}")
    params = StdioServerParameters(
        command=node,
        args=[str(BUNDLE)],
        env={"BLACKBOARD_STORAGE_DIR": str(storage_dir.resolve())},
    )
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            info = await session.initialize()
            if (info.serverInfo.name, info.serverInfo.version) != ("blackboard", "1.0.0"):
                raise BlackboardError(f"Unexpected server: {info.serverInfo}")
            tools = await session.list_tools()
            if {tool.name for tool in tools.tools} != EXPECTED_TOOLS:
                raise BlackboardError("Unexpected Blackboard tool set")
            yield Blackboard(session, board_id)
