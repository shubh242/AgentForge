"""AgentForge's live operational-tool facade."""
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ValidationError

from .tools.triage_tools import TriageTools


from .registry import REGISTRY

router = APIRouter()


class ToolMetadata(BaseModel):
    name: str
    description: str
    input_schema: dict[str, Any]


class ToolCall(BaseModel):
    tool: str
    args: dict[str, Any]


def get_tool_provider() -> TriageTools:
    return TriageTools()


@router.get("/tools")
async def list_tools() -> list[ToolMetadata]:
    return [ToolMetadata(name=d.identifier, description=d.description, input_schema=d.input_schema.model_json_schema())
            for d in REGISTRY.entries.values()]


@router.post("/call")
async def call_tool(request: ToolCall) -> Any:
    if request.tool not in REGISTRY.entries:
        raise HTTPException(status_code=404, detail="Unknown tool")
    try:
        return await REGISTRY.execute(get_tool_provider(), request.tool, request.args, REGISTRY.entries)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=502, detail="Upstream retrieval failed") from error
