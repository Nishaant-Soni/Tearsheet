"""MCP server that rejects unknown arguments and explains invalid ones plainly.

The SDK ignores argument names a tool does not have, so a misspelled option (windw=50)
would silently run with the default. It also reports invalid values as a raw pydantic
error. Only public MCPServer methods are overridden here.
"""

import difflib
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import ValidationError

MAX_VALUE_CHARS = 60


def unknown_arguments(tool: str, given: list[str], allowed: list[str]) -> str | None:
    unknown = [name for name in given if name not in allowed]
    if not unknown:
        return None
    parts = []
    for name in unknown:
        close = difflib.get_close_matches(name.lower(), allowed, n=1)
        parts.append(
            f"'{_short(name)}'" + (f" (did you mean '{close[0]}'?)" if close else "")
        )
    return (
        f"{tool} has no parameter {', '.join(parts)}. "
        f"Valid parameters: {', '.join(allowed)}."
    )


def _short(value: Any) -> str:
    text = str(value)
    return text if len(text) <= MAX_VALUE_CHARS else text[:MAX_VALUE_CHARS] + "..."


def explain(tool: str, exc: ValidationError) -> str:
    """One sentence per invalid argument, without pydantic's types and links."""
    problems = []
    for err in exc.errors(include_url=False):
        name = ".".join(str(part) for part in err["loc"])
        if err["type"] == "missing":
            problems.append(f"{name} is required.")
        elif err["type"] == "string_pattern_mismatch":  # only tickers have a pattern
            problems.append(
                f"{name}: '{_short(err['input'])}' is not a valid ticker symbol. Use "
                "1 to 15 letters, digits or . - ^ = with no spaces, e.g. AAPL, BRK-B "
                "or ^GSPC."
            )
        else:
            problems.append(f"{name}: {err['msg']} (got {_short(repr(err['input']))}).")
    return f"Invalid arguments for {tool}. {' '.join(problems)}"


class StrictMCPServer(MCPServer):
    async def list_tools(self):
        tools = await super().list_tools()
        for tool in tools:
            tool.input_schema = {**tool.input_schema, "additionalProperties": False}
        return tools

    async def call_tool(self, name, arguments, context=None):
        tool = next((t for t in await self.list_tools() if t.name == name), None)
        if tool is not None:
            allowed = list(tool.input_schema.get("properties", {}))
            if message := unknown_arguments(name, list(arguments), allowed):
                raise ToolError(message)
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError as exc:
            # The SDK's own argument check is the only ToolError caused by one.
            if isinstance(exc.__cause__, ValidationError):
                raise ToolError(explain(name, exc.__cause__)) from exc.__cause__
            raise
