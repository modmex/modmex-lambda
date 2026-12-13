"""Tools resolve ``Depends()`` with the app's container: an interface bound in an injector module, one singleton for routes and tools."""
import asyncio
import json
from abc import ABC, abstractmethod

from injector import Module, provider, singleton
from typing_extensions import Annotated

from modmex_lambda import APIGatewayHttpResolver
from modmex_lambda.dependencies import create_dependency_resolver
from modmex_lambda.event_handler.dependencies.depends import Depends
from modmex_lambda.mcp import MCPServer
from tests.conftest import http_v2_event
from tests.mcp.helpers import modern


class ILoads(ABC):
    @abstractmethod
    def find(self, origin: str) -> dict: ...


class Loads(ILoads):
    def find(self, origin: str) -> dict:
        return {"origin": origin, "instance": id(self)}


class LoadsModule(Module):
    @singleton
    @provider
    def loads(self) -> ILoads:
        return Loads()


def _server() -> MCPServer:
    server = MCPServer(name="loads")

    @server.tool()
    def find(origin: str, loads: Annotated[ILoads, Depends()]) -> dict:
        return loads.find(origin)

    return server


def _call(app: APIGatewayHttpResolver, origin: str) -> dict:
    headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2026-07-28", "Mcp-Method": "tools/call", "Mcp-Name": "find"}
    response = app.resolve(http_v2_event("POST", "/mcp", headers=headers, body=modern("tools/call", params={"name": "find", "arguments": {"origin": origin}})), object())
    result = json.loads(response["body"])["result"]
    assert result["isError"] is False
    return json.loads(result["content"][0]["text"])


def test_tools_resolve_interfaces_with_the_apps_container_and_share_its_singletons():
    resolver = create_dependency_resolver(LoadsModule())
    app = APIGatewayHttpResolver(dependency_resolver=resolver)
    app.include_mcp(_server())
    first, second = _call(app, "MEX"), _call(app, "GDL")
    assert first["origin"] == "MEX" and first["instance"] == second["instance"] == id(resolver.resolve(ILoads))


def test_a_server_with_its_own_resolver_keeps_it_also_when_called_async():
    own = create_dependency_resolver(LoadsModule())
    server = _server()
    server.dependency_resolver = own
    APIGatewayHttpResolver(dependency_resolver=create_dependency_resolver(LoadsModule())).include_mcp(server)
    assert server.dependency_resolver is own
    response = asyncio.run(server.handle_async(modern("tools/call", params={"name": "find", "arguments": {"origin": "MTY"}})))
    assert json.loads(response.result["content"][0]["text"])["instance"] == id(own.resolve(ILoads))


class FakeLoads(ILoads):
    def find(self, origin: str) -> dict:
        return {"origin": origin, "instance": "fake"}


def test_an_override_set_on_the_app_reaches_the_tools_even_after_include_mcp():
    app = APIGatewayHttpResolver(dependency_resolver=create_dependency_resolver(LoadsModule()))
    app.include_mcp(_server())
    assert _call(app, "MEX")["instance"] != "fake"
    app.dependency_overrides[ILoads] = FakeLoads
    assert _call(app, "MEX")["instance"] == "fake"
    app.dependency_overrides.clear()
    assert _call(app, "MEX")["instance"] != "fake"


def test_a_server_with_its_own_overrides_keeps_them_also_when_called_async():
    server = MCPServer(name="loads", dependency_overrides={ILoads: FakeLoads})

    @server.tool()
    def find(origin: str, loads: Annotated[ILoads, Depends()]) -> dict:
        return loads.find(origin)

    app = APIGatewayHttpResolver(dependency_resolver=create_dependency_resolver(LoadsModule()))
    app.include_mcp(server)
    app.dependency_overrides[ILoads] = Loads
    response = asyncio.run(server.handle_async(modern("tools/call", params={"name": "find", "arguments": {"origin": "MTY"}})))
    assert json.loads(response.result["content"][0]["text"])["instance"] == "fake"
