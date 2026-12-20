"""Single authoritative ToolRegistry exporting schemas for models, services, and MCP."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.inference.schemas.request import ToolDefinition
from app.tools.schemas import CallerKind, ToolPermissionClass, ToolSpec

ToolHandler = Callable[..., Awaitable[Any] | Any]


@dataclass(frozen=True)
class RegisteredTool:
    spec: ToolSpec
    handler: ToolHandler


class ToolRegistry:
    """Central dynamic registry for all AgentOS-owned tools."""

    def __init__(self) -> None:
        self._by_id: dict[str, RegisteredTool] = {}
        self._name_to_id: dict[str, str] = {}

    def register(self, spec: ToolSpec, handler: ToolHandler, *, replace: bool = False) -> None:
        if not replace and spec.id in self._by_id:
            raise ValueError(f"Tool ID already registered: {spec.id}")
        if not replace and spec.name in self._name_to_id:
            raise ValueError(f"Tool name already registered: {spec.name}")
        entry = RegisteredTool(spec=spec, handler=handler)
        self._by_id[spec.id] = entry
        self._name_to_id[spec.name] = spec.id

    def get(self, tool_id_or_name: str) -> RegisteredTool | None:
        if tool_id_or_name in self._by_id:
            return self._by_id[tool_id_or_name]
        tid = self._name_to_id.get(tool_id_or_name)
        return self._by_id.get(tid) if tid is not None else None

    def list_tools(
        self,
        *,
        category: str | None = None,
        permission_class: ToolPermissionClass | None = None,
        caller_kind: CallerKind | None = None,
    ) -> list[ToolSpec]:
        specs: list[ToolSpec] = []
        for entry in self._by_id.values():
            spec = entry.spec
            if category is not None and spec.category != category:
                continue
            if permission_class is not None and spec.permission_class != permission_class:
                continue
            if caller_kind == CallerKind.INFERENCE_WORKER and spec.permission_class in {
                ToolPermissionClass.COMMAND_EXEC,
                ToolPermissionClass.FILE_MUTATION,
                ToolPermissionClass.CREDENTIAL_OPS,
            }:
                continue
            specs.append(spec)
        return sorted(specs, key=lambda s: s.name)

    def export_tool_definitions(
        self,
        *,
        names: set[str] | None = None,
        category: str | None = None,
        caller_kind: CallerKind | None = None,
    ) -> list[ToolDefinition]:
        specs = self.list_tools(category=category, caller_kind=caller_kind)
        if names is not None:
            specs = [s for s in specs if s.name in names or s.id in names]
        return [
            ToolDefinition(
                name=spec.name,
                description=spec.description,
                parameters_schema=spec.input_schema.model_json_schema(),
            )
            for spec in specs
        ]

    def export_mcp_schemas(self, *, category: str | None = None) -> list[dict[str, object]]:
        """Export canonical MCP-compatible schema descriptors without duplicating definitions."""
        out: list[dict[str, object]] = []
        for spec in self.list_tools(category=category):
            out.append(
                {
                    "id": spec.id,
                    "name": spec.name,
                    "description": spec.description,
                    "inputSchema": spec.input_schema.model_json_schema(),
                    "permission_class": spec.permission_class.value,
                    "data_sensitivity": spec.data_sensitivity.value,
                    "cost_class": spec.cost_class.value,
                    "category": spec.category,
                }
            )
        return out
