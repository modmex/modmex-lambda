"""A tool whose input is one model, marked Body() as in an HTTP route: the
model's fields are the tool's arguments, not one argument named after it."""
from __future__ import annotations

import asyncio
import json
from typing import Annotated, Optional

import pytest
from modmex import BaseModel, Field

from modmex_lambda import Depends
from modmex_lambda.event_handler.params import Body
from modmex_lambda.mcp import MCPServer
from tests.mcp.helpers import modern


class FindLoads(BaseModel):
    workspace_id: str
    reference: str = Field(description="Any load number.")
    limit: int = 5


class Loads:
    def find(self, workspace_id: str, reference: str, limit: int) -> list[dict]:
        return [{"workspace": workspace_id, "number": reference}][:limit]


def _server():
    server = MCPServer(name="loads")

    @server.tool()
    def find_loads(args: Annotated[FindLoads, Body()], loads: Annotated[Loads, Depends()]) -> list[dict]:
        """Loads whose numbers match."""
        assert isinstance(args, FindLoads)
        return loads.find(args.workspace_id, args.reference, args.limit)

    @server.tool()
    async def count_loads(args: Annotated[FindLoads, Body()], ctx=None) -> dict:
        """How many loads match."""
        return {"reference": args.reference, "has_context": ctx is not None}

    return server


def _call(server, name, arguments, request_id=2):
    return server.handle(modern("tools/call", request_id=request_id, params={"name": name, "arguments": arguments}))


def _output(response):
    assert response is not None and response.error is None, response
    assert response.result["isError"] is False
    return json.loads(response.result["content"][0]["text"])


def test_the_schema_is_the_models_fields_with_dependencies_hidden():
    response = _server().handle(modern("tools/list"))
    schema = response.result["tools"][0]["inputSchema"]
    assert set(schema["properties"]) == {"workspace_id", "reference", "limit"}
    assert sorted(schema["required"]) == ["reference", "workspace_id"]
    assert schema["additionalProperties"] is False
    assert schema["type"] == "object"
    assert schema["properties"]["reference"]["description"] == "Any load number."
    assert "args" not in schema["properties"] and "loads" not in schema["properties"]


def test_a_call_sends_the_fields_and_the_handler_gets_the_model():
    output = _output(_call(_server(), "find_loads", {"workspace_id": "w1", "reference": "L-1053"}))
    assert output == [{"workspace": "w1", "number": "L-1053"}]


def test_an_async_body_tool_gets_the_model_and_its_context():
    async def run():
        response = await _server().handle_async(
            modern("tools/call", request_id=3, params={"name": "count_loads", "arguments": {"workspace_id": "w1", "reference": "L-7"}})
        )
        return _output(response)

    assert asyncio.run(run()) == {"reference": "L-7", "has_context": True}


@pytest.mark.parametrize(
    "arguments, message",
    [
        ({"workspace_id": "w1"}, "reference"),
        ({"workspace_id": "w1", "reference": "L-1", "city": "Querétaro"}, "Unexpected tool arguments: city"),
        ({"workspace_id": "w1", "reference": "L-1", "limit": "many"}, "limit"),
        # The nested shape a tool without Body() takes is not accepted.
        ({"args": {"workspace_id": "w1", "reference": "L-1"}}, "Unexpected tool arguments: args"),
    ],
)
def test_wrong_arguments_are_errors_that_name_the_field(arguments, message):
    response = _call(_server(), "find_loads", arguments)
    assert response.error is not None
    assert message in response.error.message


def test_without_body_a_model_parameter_keeps_its_name():
    server = MCPServer(name="loads")

    @server.tool()
    def find_loads(args: FindLoads) -> list[dict]:
        return [{"number": args.reference}]

    schema = server.handle(modern("tools/list")).result["tools"][0]["inputSchema"]
    assert list(schema["properties"]) == ["args"]
    output = _output(_call(server, "find_loads", {"args": {"workspace_id": "w1", "reference": "L-2"}}))
    assert output == [{"number": "L-2"}]


def test_body_takes_the_whole_input():
    server = MCPServer(name="loads")
    with pytest.raises(TypeError, match="move 'urgent' into its model"):

        @server.tool()
        def find_loads(args: Annotated[FindLoads, Body()], urgent: bool = False) -> list:
            return []


def test_body_must_be_a_model_and_only_one():
    server = MCPServer(name="loads")
    with pytest.raises(TypeError, match="must be a model"):

        @server.tool()
        def by_number(number: Annotated[str, Body()]) -> list:
            return []

    with pytest.raises(TypeError, match="Only one"):

        @server.tool()
        def two(a: Annotated[FindLoads, Body()], b: Annotated[FindLoads, Body()]) -> list:
            return []


class Optional_(BaseModel):
    reference: Optional[str] = None


def test_a_body_model_with_only_optional_fields_takes_an_empty_call():
    server = MCPServer(name="loads")

    @server.tool()
    def recent(args: Annotated[Optional_, Body()]) -> dict:
        return {"reference": args.reference}

    assert _output(_call(server, "recent", {})) == {"reference": None}
