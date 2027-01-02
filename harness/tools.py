"""Tool registry: OpenAI function-tool specs + dispatch."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Optional

__all__ = ["ToolRegistry"]


@dataclass
class _Tool:
    name: str
    description: str
    parameters_schema: dict
    fn: Callable
    changes: bool = False


class ToolRegistry:
    """Registry of callable tools exposed to the model as functions."""

    def __init__(self):
        self._tools: dict[str, _Tool] = {}

    def register(
        self,
        name: str,
        description: str,
        parameters_schema: Optional[dict] = None,
        fn: Optional[Callable] = None,
        *,
        parameters: Optional[dict] = None,
        changes: bool = False,
    ) -> Callable:
        """Register ``fn`` under ``name``. Returns ``fn`` (decorator-friendly).

        ``changes``: the tool changes something, so a turn that is taken up
        again must not call it a second time."""
        if not name or not isinstance(name, str):
            raise ValueError("tool name must be a non-empty string")
        if fn is None:
            raise ValueError(f"tool {name!r} requires a callable fn")
        if not callable(fn):
            raise ValueError(f"tool {name!r}: fn is not callable")
        schema = parameters_schema if parameters_schema is not None else parameters
        if schema is None:
            schema = {"type": "object", "properties": {}}
        if not isinstance(schema, dict):
            raise ValueError(f"tool {name!r}: parameters_schema must be a dict")
        self._tools[name] = _Tool(
            name=name,
            description=str(description or ""),
            parameters_schema=schema,
            fn=fn,
            changes=changes,
        )
        return fn

    def specs(self) -> list:
        """OpenAI function-tool list."""
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters_schema,
                },
            }
            for tool in self._tools.values()
        ]

    def names(self) -> list:
        return list(self._tools)

    def changes(self, name: object) -> bool:
        return name in self._tools and self._tools[name].changes

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def dispatch(self, name: str, args: Any) -> str:
        """Call tool ``name`` with dict ``args``; always returns a string.

        Unknown tools, non-dict args, missing required args and tool
        exceptions produce a JSON error payload string instead of raising.
        The agent layer turns that payload into a tool_result/tool_error
        pair carrying the originating tool_call_id.
        """
        def error(message: str) -> str:
            return json.dumps({"error": message, "tool": str(name)})

        tool = self._tools.get(name) if isinstance(name, str) else None
        if tool is None:
            return error(f"unknown tool: {name!r}")
        if not isinstance(args, dict):
            return error(
                f"tool {name!r} arguments must be a dict, "
                f"got {type(args).__name__}"
            )
        required = tool.parameters_schema.get("required") or []
        missing = [key for key in required if key not in args]
        if missing:
            return error(
                f"tool {name!r} missing required argument(s): "
                f"{', '.join(str(m) for m in missing)}"
            )
        try:
            result = tool.fn(**args)
        except TypeError as exc:
            # e.g. unexpected keyword argument from the model
            return error(f"tool {name!r} bad arguments: {exc}")
        except Exception as exc:
            return error(f"tool {name!r} failed: {exc}")
        if isinstance(result, str):
            return result
        try:
            return json.dumps(result)
        except (TypeError, ValueError):
            return str(result)
