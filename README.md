# modmex-lambda

AWS Lambda utilities for API Gateway and event-driven workloads.

[![CI](https://img.shields.io/github/actions/workflow/status/modmex/modmex/ci.yml?branch=main&logo=github&label=CI)](https://github.com/modmex/modmex/actions/workflows/ci.yml)
[![Coverage](https://img.shields.io/codecov/c/github/modmex/modmex-lambda?label=coverage)](https://codecov.io/gh/modmex/modmex-lambda)
[![PyPI](https://img.shields.io/pypi/v/modmex-lambda.svg)](https://pypi.org/project/modmex-lambda/)
[![Python Versions](https://img.shields.io/pypi/pyversions/modmex-lambda.svg)](https://pypi.org/project/modmex-lambda/)
[![License](https://img.shields.io/github/license/modmex/modmex-lambda.svg)](https://github.com/modmex/modmex-lambda/blob/main/LICENSE)

`modmex-lambda` is a Lambda utility layer, not an ASGI framework. It focuses on
API Gateway proxy events, fast routing, request binding, response serialization,
middleware, dependency injection, stream sources, parsing, and structured
logging.

The fuller documentation site lives in [`docs/`](docs/).

## Install

```bash
pip install modmex-lambda
```


`injector` support is included for REST and stream dependency resolution:

```bash
pip install modmex-lambda
```

With Poetry:

```bash
poetry add modmex-lambda
```

## API Gateway Resolvers

Choose the resolver that matches the API Gateway payload version used by your
Lambda integration:

- `APIGatewayRestResolver` for REST API payload v1.
- `APIGatewayHttpResolver` for HTTP API payload v2 and Lambda Function URLs.

```python
from modmex_lambda import APIGatewayHttpResolver

app = APIGatewayHttpResolver()


@app.get("/ping")
def ping():
    return {"message": "pong"}


def handler(event, context):
    return app.resolve(event, context)

```

The internal base resolver is intentionally not exported from the package root;
application code should select REST or HTTP explicitly.

## Routing

Routes are declared with decorators:

```python
@app.get("/users/<user_id>")
def get_user(user_id: int):
    return {"user_id": user_id}


@app.post("/users", status_code=201)
def create_user():
    return {"id": 42}
```

Supported route decorators include `get`, `post`, `put`, `patch`, `delete`,
`options`, and `any`.

You can also declare routes on a standalone router and include it in the
resolver:

```python
from modmex_lambda import APIGatewayHttpResolver
from modmex_lambda.routing import Router

app = APIGatewayHttpResolver()
router = Router()


@router.get("/health")
def health():
    return {"ok": True}


app.include_router(router)
```

Routers can also strip deployment prefixes:

```python
app = APIGatewayHttpResolver(strip_prefixes=["/prod"])
```

## Request Binding

Use `typing.Annotated` with the public parameter markers:

- `Path()`
- `Query()`
- `Header()`
- `Cookie()`
- `Body()`

```python
from typing import Annotated

from modmex import BaseModel
from modmex_lambda import APIGatewayHttpResolver, Request
from modmex_lambda.event_handler.params import Body, Header, Path, Query

app = APIGatewayHttpResolver()


class CreateUserRequest(BaseModel):
    name: str
    age: int | None = None


@app.post("/users", status_code=201)
def create_user(
    payload: Annotated[CreateUserRequest, Body()],
    tenant_id: Annotated[str, Header(name="x-tenant-id")],
    request: Request,
):
    return {
        "id": 42,
        "tenant_id": tenant_id,
        "route": request.route,
        "payload": payload.model_dump(),
    }


@app.get("/users/<user_id>")
def get_user(
    user_id: Annotated[int, Path()],
    include_orders: Annotated[bool, Query()] = False,
):
    return {"user_id": user_id, "include_orders": include_orders}
```

For headers, simple scalar parameters can use `Header(name="x-header-name")`.
Header models are also supported; field names are exposed as dash-case aliases.

```python
class HeaderModel(BaseModel):
    x_tenant_id: str


@app.get("/me")
def me(headers: Annotated[HeaderModel, Header()]):
    return {"tenant": headers.x_tenant_id}
```

## Responses

Route return values are converted to API Gateway proxy responses:

- `dict` and `list` become JSON responses.
- `str` becomes a text response.
- `bytes` are base64 encoded.
- `None` returns an empty response.
- `(body, status_code)` sets the response status.
- `Response` gives full control over status, headers, cookies, and content type.

Use plain return values for simple JSON endpoints:

```python
from modmex import BaseModel


class User(BaseModel):
    id: int
    name: str


@app.get("/users/<user_id>")
def get_user(user_id: int):
    user = User(id=user_id, name="Ada")
    return user.model_dump()


@app.post("/users", status_code=201)
def create_user():
    user = User(id=42, name="Ada")
    return user.model_dump()


@app.delete("/users/<user_id>")
def delete_user(user_id: int):
    return {"deleted": user_id}, 202
```

Use `Response` when the endpoint needs explicit response metadata. If you are
returning the same `User` model, pass `user.model_dump_json()` as the body and
set `content_type="application/json"`:

```python
from modmex_lambda import Response
from modmex_lambda.shared.cookies import Cookie


@app.get("/session")
def session():
    user = User(id=42, name="Ada")
    return Response(
        status_code=200,
        content_type="application/json",
        body=user.model_dump_json(),
        headers={"x-app": "users"},
        cookies=[
            Cookie(
                "session",
                "abc",
                path="/",
                http_only=True,
                secure=True,
                max_age=3600,
            ),
        ],
    )
```

`Response` accepts:

- `status_code`: the HTTP status code returned to API Gateway.
- `body`: a JSON-serializable object, `str`, `bytes`, or `None`.
- `content_type`: sets `Content-Type` unless the header is already present.
- `headers`: a mapping of header names to a string or list of strings.
- `cookies`: a list of `Cookie` objects.
- `compress`: overrides route-level gzip compression for that response.

When `Content-Type` starts with `application/json`, non-string bodies are
serialized with the app serializer. Binary bodies are base64 encoded.

For `modmex` models, prefer `model_dump()` when returning plain JSON objects.
Use `model_dump_json()` when you already need to build a `Response` and want to
send the serialized JSON string directly with `content_type="application/json"`.

```python
@app.get("/avatar/<user_id>")
def avatar(user_id: int):
    image_bytes = load_avatar(user_id)
    return Response(
        status_code=200,
        content_type="image/png",
        body=image_bytes,
        headers={"Cache-Control": "max-age=3600"},
    )
```

Route options can add response behavior without constructing `Response` in every
handler:

```python
@app.get("/report", cache_control="max-age=60", compress=True)
def report():
    return {"items": build_report()}
```

Compression is applied only when the request includes `Accept-Encoding: gzip`.
REST API responses use `multiValueHeaders`; HTTP API responses use the v2
`headers` and `cookies` shape.

## Middleware

Middleware receives the resolver instance and a `next_middleware` callable.
Global middleware can be registered with `use` or `@app.middleware`; route
middleware can be attached per route.

```python
from modmex_lambda import Response
from modmex_lambda.event_handler.middlewares import NextMiddleware


@app.middleware
def require_auth(app: APIGatewayHttpResolver, next_middleware: NextMiddleware) -> Response:
    if app.current_event.headers.get("x-auth") != "ok":
        return Response(status_code=401, body={"message": "Unauthorized"})
    return next_middleware(app)
```

Global middleware runs first, then route middleware, then the route's parameters
(path, query, headers, body) are read and validated: a request a middleware refuses
is refused before its body is parsed (since 0.9.0; before, parameters were validated
first).

Middleware also wraps routing fallbacks, so `404` and `405` responses still flow
through the middleware chain.

## Dependency Injection

`Depends` resolves a handler's parameters: plain functions (which may depend on
other functions and on the `Request`), or services from an `injector` container.
The same `Depends` works in REST routes and MCP tools; stream rules resolve from
the same container (see [One container for routes, MCP tools and
streams](#one-container-for-routes-mcp-tools-and-streams)).

### Function dependencies

```python
from typing import Annotated

from modmex_lambda import Depends, Request
from modmex_lambda.event_handler.params import Path


class UserRepository:
    def __init__(self, *, tenant_id: str, token: str):
        self.tenant_id = tenant_id
        self.token = token

    def get_user(self, user_id: int) -> dict:
        # Replace this with a database or service call.
        return {"id": user_id, "tenant_id": self.tenant_id}


def get_token() -> str:
    return "token"


def get_tenant_id(request: Request) -> str:
    return request.headers["x-tenant-id"]


def get_user_repository(
    tenant_id: Annotated[str, Depends(get_tenant_id)],
    token: Annotated[str, Depends(get_token)],
) -> UserRepository:
    return UserRepository(tenant_id=tenant_id, token=token)


@app.get("/users/<user_id>")
def get_user(
    user_id: Annotated[int, Path()],
    repository: Annotated[UserRepository, Depends(get_user_repository)],
):
    return repository.get_user(user_id)
```

### A container for services

For services built from other services, use an `injector` container. Bind each
interface to its implementation in a `Module`, build the resolver with
`create_dependency_resolver(...)` and pass it to the app. `Depends()` without a
callable resolves the parameter's annotation from the container:

```python
from abc import ABC, abstractmethod
from typing import Annotated

from injector import Module, provider, singleton
from modmex_lambda import APIGatewayHttpResolver, Depends, create_dependency_resolver
from modmex_lambda.connectors.idynamodb import IDynamodbConnector
from modmex_lambda.event_handler.params import Path


class IUserRepository(ABC):
    @abstractmethod
    def get(self, user_id: str) -> dict: ...


class UserRepository(IUserRepository):
    def __init__(self, connector: IDynamodbConnector):
        self.connector = connector

    def get(self, user_id: str) -> dict:
        ...


class IUserService(ABC):
    @abstractmethod
    def get_user(self, user_id: str) -> dict: ...


class UserService(IUserService):
    def __init__(self, repository: IUserRepository):
        self.repository = repository

    def get_user(self, user_id: str) -> dict:
        return self.repository.get(user_id)


class ServiceModule(Module):
    @singleton
    @provider
    def provide_repository(self, connector: IDynamodbConnector) -> IUserRepository:
        return UserRepository(connector)

    @singleton
    @provider
    def provide_service(self, repository: IUserRepository) -> IUserService:
        return UserService(repository)


# Once per Lambda, at import: warm invocations reuse the container and its singletons.
dependency_resolver = create_dependency_resolver(ServiceModule())
app = APIGatewayHttpResolver(dependency_resolver=dependency_resolver)


@app.get("/users/<user_id>")
def get_user(
    user_id: Annotated[str, Path()],
    users: Annotated[IUserService, Depends()],
):
    return users.get_user(user_id)

handler = app.handler
```

`create_dependency_resolver(*modules)` is an `InjectorDependencyResolver` over
`Injector([AwsConnectorsModule(), *modules])`. `AwsConnectorsModule` provides the
built-in AWS connectors as singletons: `IDynamodbConnector` (table from
`ENTITY_TABLE_NAME` or `EVENT_TABLE_NAME`), `IEventBridgeConnector`,
`IEventBridgeSchedulerConnector`, `ICloudWatchConnector`, `ILambdaConnector`,
`IS3Connector`, `ISNSConnector` and `ISQSConnector`. Build your own
`InjectorDependencyResolver(Injector([...]))` to leave them out.

`Depends()` without a callable needs a container: with no resolver, the
annotation itself is called (`IUserService()`), which fails for an interface.

#### Lifetimes

| What | Lives |
|---|---|
| A `Depends(...)` value | One request: a dependency asked twice in a request (or by two dependencies) is solved once. `use_cache=False` solves it every time. |
| A `@singleton` binding | The container: every invocation of a warm Lambda environment. |
| A binding without scope | A new object each time it is resolved. |

So build the resolver **once, at module level**, never inside the handler: a
container per invocation throws away its singletons (clients, connections) on
every call.

#### One container for routes, MCP tools and streams

A service usually has several entrypoints (REST, MCP, listener, trigger). Give
them all the same resolver factory:

```python
# service_provider.py
def get_dependency_resolver():
    return create_dependency_resolver(DatabaseModule(), ServiceModule())

# rest/handler.py
app = APIGatewayHttpResolver(dependency_resolver=get_dependency_resolver())

# mcp/handler.py: include_mcp hands the app's resolver to the tools
app = APIGatewayHttpResolver(dependency_resolver=get_dependency_resolver())
app.include_mcp(mcp, path="/things/mcp")

# listener/handler.py: rules resolve from the source's resolver
handler = SqsSource(registry, dependency_resolver=get_dependency_resolver()).handle
```

A stream rule asks the flavor that runs it for what it needs:

```python
def notify(uow, task):
    return task.resolve(INotifyUseCase).send(uow["event"])

registry = RulesRegistry().registry(Task({"id": "notify", "event_type": "thing-created", "execute": notify}))
```

#### Overrides in tests

`app.dependency_overrides` replaces a dependency in the app's routes and in the
tools of the MCP servers it mounts (`include_mcp`), until it is removed; the key
is the callable or the annotation given to `Depends`:

```python
app.dependency_overrides[get_token] = lambda: "test-token"
app.dependency_overrides[IUserService] = lambda: FakeUserService()
...
app.dependency_overrides.clear()
```

An `MCPServer` given its own `dependency_overrides` keeps them.

Stream rules resolve from the container (`task.resolve(...)`), not through
`Depends`, so overrides don't apply to them. Test them with a resolver built for
the test: a module installed after the real ones replaces their bindings, or keep
the real bindings and mock the AWS clients they use.

```python
class TestModule(Module):
    @provider
    def provide_service(self) -> IUserService:
        return FakeUserService()


test_resolver = create_dependency_resolver(ServiceModule(), TestModule())
```

Disable dependency caching when a dependency must run every time:

```python
def next_counter() -> int:
    ...


@app.get("/counter")
def counter(value: Annotated[int, Depends(next_counter, use_cache=False)]):
    return {"value": value}
```

## Exception Handling

Built-in error responses:

- request validation errors return `400`, including a body that is not JSON (`{"loc": ["body"], "type": "json_invalid"}`).
- every `ServiceError` returns its own status as JSON, `{"message": <msg>}`:
  `BadRequestError` `400`, `UnauthorizedError` `401`, `ForbiddenError` `403`, `NotFoundError` `404`,
  `MethodNotAllowedError` `405`, or `ServiceError(status_code, msg)` for any other.

Custom handlers can be registered per exception type. The most specific handler
wins.

```python
from modmex_lambda import Response


class DomainError(Exception):
    pass


@app.exception_handler(DomainError)
def on_domain_error(exc: DomainError):
    return Response(status_code=409, body={"message": str(exc)})
```

If a custom exception handler raises, the resolver falls back to the default
error response when one exists.

An exception with no handler is re-raised: the invocation fails, so Lambda's
`Errors` metric and alarms see it, and API Gateway answers with a generic 5xx.
That response carries no CORS headers, so a browser reports a CORS error instead
of the 500. If browsers call the API, register a catch-all handler, which gets
the route's CORS headers, and log the exception so it stays visible:

```python
@app.exception_handler(Exception)
def on_unexpected(exc: Exception):
    logger.exception("Unhandled error")
    return Response(status_code=500, body={"message": "Internal server error"})
```

## CORS

Pass `CORSConfig` to the resolver to add CORS headers and automatic preflight
behavior.

```python
from modmex_lambda import APIGatewayHttpResolver
from modmex_lambda.event_handler.cors import CORSConfig

app = APIGatewayHttpResolver(
    cors=CORSConfig(
        allow_origin="https://app.example",
        allow_headers=["X-Tenant-Id"],
        allow_credentials=True,
    ),
)
```

## Parser

```python
from modmex_lambda.parser import event_parser, parse

parsed = parse(event={"name": "Ada"}, model=MyModel)


@event_parser(model=MyModel)
def lambda_handler(event: MyModel, context):
    ...
```

## Event Source Data Classes

Current scoped data classes include:

- `APIGatewayProxyEvent` and `APIGatewayProxyEventV2`
- `APIGatewayRestEvent` and `APIGatewayHttpEvent` aliases
- `APIGatewayAuthorizerEvent`
- `APIGatewayWebSocketEvent`
- Cognito User Pool trigger wrappers

```python
from modmex_lambda.data_classes import APIGatewayHttpEvent
from modmex_lambda.event_sources import event_source


@event_source(data_class=APIGatewayHttpEvent)
def lambda_handler(event: APIGatewayHttpEvent, context):
    return {"path": event.path}
```

## Validation

Modmex is the default validation and coercion engine. It is used for path,
query, header, cookie, and body parameters declared with `Annotated`, and it is
paired with the default JSON serializer for common values like enums, dates,
datetimes, decimals, and dataclasses.

```python
from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Annotated

from modmex import BaseModel
from modmex_lambda import APIGatewayHttpResolver
from modmex_lambda.event_handler.params import Body, Path, Query

app = APIGatewayHttpResolver()


class Plan(str, Enum):
    FREE = "free"
    PRO = "pro"


class CreateAccount(BaseModel):
    name: str
    plan: Plan = Plan.FREE
    trial_ends_on: date | None = None


class Account(BaseModel):
    id: int
    name: str
    plan: Plan
    balance: Decimal


@app.post("/accounts", status_code=201)
def create_account(payload: Annotated[CreateAccount, Body()]):
    account = Account(
        id=42,
        name=payload.name,
        plan=payload.plan,
        balance=Decimal("0.00"),
    )
    # Return model_dump() when you want the response body to be a JSON object.
    return account.model_dump()


@app.get("/accounts/<account_id>")
def get_account(
    account_id: Annotated[int, Path()],
    include_usage: Annotated[bool, Query()] = False,
):
    return {
        "id": account_id,
        "include_usage": include_usage,
        "created_on": date(2026, 1, 1),
    }
```

If validation fails, the resolver returns `400` with a compact validation error
payload. For domain-specific errors, register an exception handler and return a
`Response` with the shape your API expects.

## Logging

```python
from modmex_lambda import Logger

logger = Logger()


@logger.inject_lambda_context(log_event=True)
def lambda_handler(event, context):
    logger.append_keys(tenant_id="mx")
    logger.info("request received")
```

The logger emits structured JSON, reads `LOG_LEVEL`, uses `SERVICE_NAME` or
`AWS_LAMBDA_FUNCTION_NAME` when no service is passed, and can extract Lambda
request IDs and API Gateway correlation IDs. The `inject_lambda_context`
decorator resets logger state by default for warm Lambda invocations, injects
Lambda metadata, and can optionally log the incoming event.

## Tracing

Tracing is optional and lazy. The core package does not require
`opentelemetry-api`, does not initialize an SDK/exporter, and does not import
OpenTelemetry during `import modmex_lambda`.

`Tracer` uses OpenTelemetry when an OpenTelemetry runtime is available. For
Lambda, the recommended runtime is the AWS Distro for OpenTelemetry (ADOT)
Lambda layer.

The example below uses Serverless Framework. If you use another IaC tool, the
same pieces are required: enable Lambda tracing, attach the ADOT Python layer
for the AWS region where the function runs, and configure the OpenTelemetry
environment variables.

```yaml
provider:
  name: aws
  runtime: python3.12
  region: mx-central-1
  tracing:
    lambda: true

functions:
  api:
    handler: app.lambda_handler
    layers:
      - arn:aws:lambda:mx-central-1:610118373846:layer:AWSOpenTelemetryDistroPython:13
    environment:
      AWS_LAMBDA_EXEC_WRAPPER: /opt/otel-instrument
      OTEL_SERVICE_NAME: ${self:service}
```

Do not bundle `opentelemetry-*` packages in your function when using the ADOT
layer. The layer provides the OpenTelemetry runtime; bundling a different
version can conflict with the layer. Public ADOT layer ARNs are regional, so
use the ARN that matches your configured AWS region.

```python
from modmex_lambda import Tracer

tracer = Tracer(service="orders")


@tracer.capture_lambda_handler
def lambda_handler(event, context):
    return handle(event)


@tracer.capture_method(name="handle_order")
def handle(event):
    tracer.set_attribute("tenant_id", event.get("tenant_id"))
    return {"ok": True}
```

If OpenTelemetry is not installed or configured, the tracer is a no-op. Use an
external OpenTelemetry setup, such as an ADOT Lambda layer or your own SDK
configuration, when spans should be exported.

When decorating route handlers, put the route decorator above
`capture_method`, so the router registers the traced function:

```python
@app.post("/todos")
@tracer.capture_method(name="create_todo")
def create_todo(todo: Annotated[Todo, Body()]) -> dict:
    return todo.model_dump()
```


## Stream Handlers

Event-driven Lambda handlers live under `modmex_lambda.stream`. Use them for
listeners and triggers backed by SQS, SNS, Kinesis, DynamoDB Streams, S3, and
other common AWS event sources.

```python
from modmex_lambda.stream.flavors.cdc import CdcRule, ChangeDataCapture
from modmex_lambda.stream.rules_registry import RulesRegistry
from modmex_lambda.stream.sources import dynamodb_source
from modmex_lambda.stream.utils.contracts import DynamoDBEvent, Uow


def to_user_created_event(uow: Uow[DynamoDBEvent]) -> DynamoDBEvent:
    user = uow["event"]["raw"]["new"]
    return {
        "id": f"user-created:{user['id']}",
        "type": "user-created",
        "partition_key": user["id"],
        "user": user,
    }


rule: CdcRule[DynamoDBEvent] = {
    "id": "publish-user-created",
    "event_type": "USER-created",
    "to_event": to_user_created_event,
}


registry = RulesRegistry().registry(
    ChangeDataCapture[DynamoDBEvent](rule)
)


@dynamodb_source(registry)
def handler(event, context):
    return {"statusCode": 200}
```

Streams include source normalizers, rule registries, filters, flavors, AWS
connectors, and operators for common event-driven patterns.

## Stream Core Concepts

`modmex_lambda.stream` is source-first: a source parses a raw AWS Lambda event
into units of work, binds a registry, and runs one or more flavor pipelines.

```text
AWS event source -> Source -> UOWs -> RulesRegistry -> Flavor(s)
```

Use it when one Lambda batch should run several independent reactions while
keeping the rest of the batch moving if one record fails.

Common reactions include:

- publish domain events to EventBridge;
- store and correlate events;
- update DynamoDB materialized views;
- write messages to SNS or SQS;
- write objects to S3;
- execute domain tasks.

### Sources

A source answers “where did this Lambda event come from?” Built-in sources
normalize DynamoDB Streams, Kinesis, S3, SNS, and SQS events.

```python
from modmex_lambda.stream.sources import (
    DynamoDBSource,
    KinesisSource,
    S3Source,
    SnsSource,
    SqsSource,
    dynamodb_source,
    kinesis_source,
    s3_source,
    sns_source,
    sqs_source,
)
```

Class and decorator helpers accept the same runtime options:

```python
handler = KinesisSource(
    registry,
    concurrency=False,
    on_next=on_next,
    on_error=on_error,
    on_completed=on_completed,
    dependency_resolver=dependency_resolver,
).handle
```

SQS, Kinesis and DynamoDB sources answer AWS with the records to retry
(`batchItemFailures`); their event source mappings need
`functionResponseType: ReportBatchItemFailures`. See
[Failures And Retries](#failures-and-retries).

`DynamoDBSource` also accepts parser options when table attributes use custom
names:

```python
DynamoDBSource(
    registry,
    parser_options={
        "pk_fn": "pk",
        "sk_fn": "sk",
        "discriminator_fn": "discriminator",
        "event_type_prefix": "ENTITY",
    },
)
```

### Registry And Rules

A registry is the explicit list of flavor instances a source should run:

```python
from modmex_lambda.stream.flavors.cdc import ChangeDataCapture
from modmex_lambda.stream.flavors.materialize import Materialize
from modmex_lambda.stream.rules_registry import RulesRegistry

registry = (
    RulesRegistry()
    .registry(ChangeDataCapture({
        "id": "thing-cdc",
        "event_type": "THING-created",
        "to_event": to_event,
    }))
    .registry(Materialize({
        "id": "thing-materialized",
        "event_type": "thing-created",
        "to_update_request": to_update_request,
    }))
)
```

All built-in flavor rules share:

- `id`: unique pipeline id.
- `event_type`: string, list of strings, or callable matcher.
- `filters`: optional content filters that receive `(uow, rule)`.

### Unit Of Work

Every source creates serializable UOW dictionaries:

```python
{
    "pipeline": "thing-cdc",
    "record": {...},  # original AWS record
    "event": {
        "id": "event-id",
        "type": "thing-created",
        "timestamp": 1548967022000,
        "partition_key": "thing-1",
        "tags": {...},
    },
}
```

DynamoDB stream events also include `event["raw"]` with the mapped `new` and
`old` images.

### Runtime Callbacks

Sources expose lifecycle callbacks that are useful in tests, metrics, and
custom observability:

```python
completed = []
errors = []
items = []

handler = KinesisSource(
    registry,
    concurrency=False,
    on_next=lambda pipeline_id, uow: items.append((pipeline_id, uow)),
    on_error=lambda pipeline_id, error: errors.append((pipeline_id, error)),
    on_completed=lambda pipeline_id: completed.append(pipeline_id),
).handle
```

Use `concurrency=False` in tests when deterministic order matters.

### Failures And Retries

A Lambda batch carries several records, and every record runs through every rule
of the registry. A failure therefore belongs to **one rule on one record**, while
AWS can only retry **whole records**. modmex-lambda handles the two on their own
paths:

- the **record** goes back to its source only when it was not processed (an
  unexpected error);
- the **rule** that failed on a record publishes a `fault` event, and that fault
  is resubmitted to that rule alone, so the rules that already succeeded don't
  run again.

#### Faults and unexpected errors

| | Fault | Unexpected error |
|---|---|---|
| What | An exception inside a rule's callback | An exception anywhere else in a pipeline |
| Where | `execute`, `emit`, `to_event`, `to_update_request`, `to_s3`, correlation keys and expressions, and the built-in AWS operators (DynamoDB, S3, SNS, SQS, Lambda, CloudWatch) | `event_type` and `filters` matchers, `execute_operators`, custom flavors and operators that don't use `faulty` |
| The rest of the batch | Keeps running, in that rule and in the others | That rule stops for the records still to come; the other rules keep running |
| The record | Acknowledged: it is not retried | Sent back to its source (see below) |
| Trace | A `fault` event on the bus, `on_fault(err)` | `on_error(pipeline_id, err)` and the log |

So raising inside a rule's `execute` (a use case that fails, a provider that
answers 500) is a fault: it does not block the batch and it is not retried by the
source. A custom step becomes a fault when it is wrapped with `faulty`:

```python
from modmex_lambda.stream.utils.faults import faulty
from modmex_lambda.stream.utils.operators import try_map

source.pipe(try_map(faulty(my_step)))
```

An unexpected error that carries the unit of work (`err.uow = uow`) is attributed
to that record; otherwise every record of the batch is considered unprocessed.

#### What goes back to the source

SQS, Kinesis and DynamoDB sources answer AWS with the records to retry instead of
failing the whole invocation. The answer has the same shape for the three:

```python
{"batchItemFailures": [{"itemIdentifier": "..."}]}
```

| | SQS | Kinesis / DynamoDB Streams | SNS / S3 | Resubmission |
|---|---|---|---|---|
| Item identifier | `messageId` | the record's sequence number | — | — |
| No failure | `{"batchItemFailures": []}` | same | `{"statusCode": 200}` | `{"batchItemFailures": []}` |
| Fault | not listed (unless `retry_faults=True`) | same | not raised | not raised: a new fault |
| `RetryLater` | that record is listed, no fault, no error | same | a fault | a fault |
| Unexpected error on a known record | that record is listed | that record is listed | raised | raised |
| Unexpected error, record unknown | every record is listed | every record is listed | raised | raised |
| Failed record without identifier | the invocation fails | the invocation fails | — | — |
| What AWS retries | only the listed messages | the shard restarts from the lowest listed sequence number: the records after it run again too | the whole event | nothing: the caller sees the error |

With a decorated handler, the answer is merged into the handler's own response
(`{"statusCode": 200, "batchItemFailures": [...]}`). `report_batch_item_failures=False`
turns reporting off for one source: unexpected errors are raised again and AWS
retries the whole batch (`raise_on_error=False` then only reports them through
`on_error`).

#### Setting up the event source

Reporting is on by default in the code, but **AWS only reads the answer when the
event source mapping has `FunctionResponseTypes: [ReportBatchItemFailures]`**.
Without it AWS takes every record as processed and failures are lost. Bound the
retries too, so a record that always fails can't block its queue or shard:

```yaml
functions:
  listener:
    handler: src/listener/handler.handler
    events:
      - sqs:
          arn:
            Fn::GetAtt: [ListenerQueue, Arn]
          batchSize: 10
          functionResponseType: ReportBatchItemFailures
  trigger:
    handler: src/trigger/handler.handler
    events:
      - stream:
          type: dynamodb
          arn:
            Fn::GetAtt: [EntitiesTable, StreamArn]
          functionResponseType: ReportBatchItemFailures
          maximumRetryAttempts: 5
          bisectBatchOnFunctionError: true
          destinations:
            onFailure:
              type: sqs
              arn:
                Fn::GetAtt: [TriggerFailures, Arn]

resources:
  Resources:
    ListenerQueue:
      Type: AWS::SQS::Queue
      Properties:
        # Above the function's timeout.
        VisibilityTimeout: 180
        RedrivePolicy:
          deadLetterTargetArn:
            Fn::GetAtt: [ListenerDeadLetterQueue, Arn]
          maxReceiveCount: 3
    ListenerDeadLetterQueue:
      Type: AWS::SQS::Queue
    TriggerFailures:
      Type: AWS::SQS::Queue
```

The handler needs nothing else:

```python
handler = SqsSource(registry, dependency_resolver=resolver).handle
```

The dead-letter queue and the on-failure destination are the last resort: they
only receive records that failed the whole function (timeouts, out of memory, a
record that can't be parsed, or the same unexpected error on every attempt).
Rule failures travel as faults.

#### Fault events

Faults are published to `BUS_NAME` at the end of the invocation, with
`DetailType: "fault"`:

```python
{
    "id": "...",
    "type": "fault",
    "timestamp": 1765650000000,
    "partition_key": "...",
    "tags": {
        "functionname": "things-service-dev-listener",
        "pipeline": "thing-created-notify",   # the rule that failed
        # only on the fault of a resubmission:
        "resubmitted_from": "...",            # the fault that was retried
        "first_fault_id": "...",              # the first fault of the chain
        "attempt": 2,                         # the first fault is 1
    },
    "err": {"name": "RuntimeError", "message": "...", "stack": "..."},
    "uow": {"pipeline": "...", "record": {...}, "event": {...}},  # the source record
}
```

Nothing consumes them by default: subscribe a service that stores them, alerts
and resubmits (an EventBridge rule on `{"detail-type": ["fault"]}`). A fault
nobody reads is a failure nobody hears about.

#### Resubmit a fault to its rule

`resubmission(fault)` builds the payload that runs only the failed rule on the
fault's records; `resubmission_target(fault)` names the function. Invoke it
synchronously, so the caller knows at once whether it worked:

```python
import json
from modmex_lambda.stream.utils.resubmit import resubmission, resubmission_target

answer = lambda_client.invoke(
    FunctionName=resubmission_target(fault),
    InvocationType="RequestResponse",
    Payload=json.dumps(resubmission(fault)),
)
failed_again = "FunctionError" in answer
```

The payload is the original records plus
`{"resubmit": {"pipeline", "fault_id", "first_fault_id", "attempt"}}`. The source
reads that marker, runs only that rule and puts the marker on each unit of work.
It works the same for SQS, Kinesis and DynamoDB functions, since the function is
invoked directly with the records.

- If the rule faults again, a new fault is published with `resubmitted_from`,
  `first_fault_id` and `attempt`: stop after a few attempts.
- An unexpected error always fails a resubmission (there is no queue to read
  batch item failures), whatever `raise_on_error` or `report_batch_item_failures`
  say: the caller gets a `FunctionError`.
- A rule id the function no longer has (renamed, removed) raises `ValueError`
  instead of answering as if it had run.
- A fault without its rule (`tags.pipeline` is `undefined`) or without a source
  record can't be resubmitted: `resubmission` raises `ValueError`.

#### `RetryLater`: try again later, without a fault

A step whose work can't run now but will later (a lock another invocation holds, a
resource still being created) raises `RetryLater`. Its record goes back to the
source with no fault published and no error logged, whatever `retry_faults` says;
only an `info` line names the rule:

```python
from modmex_lambda.stream import RetryLater


def message_turn(uow, task):
    try:
        task.resolve(ITurns).on_message(uow['event']['message'])
    except SessionBusy as busy:
        raise RetryLater(f'session {busy} is busy') from busy
```

The record comes back once even when several rules ask for it. Every rule of the
registry runs on it again, so the other rules must tolerate a second delivery (see
Idempotency). Where nothing reads batch item failures (reporting off, SNS, S3, a
resubmission) it becomes a fault like any other. It is never raised past the rule:
raise it only inside a rule's steps (`faulty`, as `execute` is), because an
exception outside them stops the whole stream.

On SQS, a record that goes back counts as a receive, and after the queue's
`maxReceiveCount` it lands in the dead-letter queue: records waiting on a busy lock
spend the budget meant for errors, and the ones that lost the same lock all come
back together after the visibility timeout. `retry_later_requeue=True` sends a
copy of the record to its queue instead, delayed a random number of seconds within
`retry_later_delay`, and counts the original as processed. The copy keeps the body
and the message attributes and counts its requeues in the `modmex-retry-later`
attribute; past `retry_later_limit`, or when sending fails, it goes back as a
batch item failure. The function needs `sqs:SendMessage` on its queue:

```python
handler = SqsSource(
    registry,
    retry_later_requeue=True,
    retry_later_delay=(5, 60),   # seconds, at random
    retry_later_limit=30,
).handle
```

#### `retry_faults`

`retry_faults=True` sends the records of faults back to the source as well, and
**every rule runs on them again**. Use it only when the fault is expected to
clear by waiting (a lock held by another invocation, a resource still being
created) and every rule of the registry tolerates running twice:

```python
handler = SqsSource(registry, retry_faults=True).handle
```

#### Idempotency

Any record can be delivered more than once: SQS delivers at least once, a stream
restarts from the lowest failed sequence number, and a resubmission repeats
whatever the rule did before it failed. Rules that save projections or upsert by
id tolerate it; rules that send an email or a text, place a call, charge or
publish events need an idempotency key (the event id plus the rule id, written
with a condition) before the side effect.

#### Testing failures

Build the source event with the `to_*_records` helpers and assert the answer.
Faults are published to EventBridge when the invocation ends, so mock the
EventBridge client (or patch `modmex_lambda.stream.runner.flush_faults`) in tests:

```python
from modmex_lambda.stream.events.sqs import to_sqs_records

faults = []
source = SqsSource(registry, concurrency=False, on_fault=faults.append)
answer = source.handle(to_sqs_records([{"body": json.dumps(event)}]), None)

assert answer == {"batchItemFailures": []}          # a fault doesn't send the record back
assert faults[0].uow["pipeline"] == "thing-created-notify"
```

Test a resubmission by handling `resubmission(fault)` with the same source (build
the fault with `format_fault(err)` from `modmex_lambda.stream.utils.faults`).

#### Logging and custom sources

Logging a unit of work (`print_start` / `print_end`) never fails a pipeline: an
error there is logged as a warning.

`run(...)` returns a `RunResult` with the faulted units of work (`faulted`) and
the `(pipeline_id, error)` pairs (`errors`), for sources of your own. A custom
`SourceHandler` reports batch item failures when it is given an
`item_identifier(record)`.

### Publisher Options

Flavors that publish to EventBridge use a shared publisher. Configure it with
`publisher_options`:

```python
ChangeDataCapture(
    {
        "id": "thing-cdc",
        "event_type": "THING-created",
        "to_event": to_event,
    },
    publisher_options={
        "bus_name": "domain-events",
        "source": "things.write-model",
        "batch_size": 10,
    },
)
```

If `bus_name` is omitted, the publisher uses `BUS_NAME`. If `source` is omitted,
it uses `BUS_SRC` or `custom`.

### Shared Dependency Injection

Sources take the same `dependency_resolver` as the REST app, and bind it to every
flavor of the registry. A rule resolves what it needs through the flavor that
runs it (`task.resolve(IThing)`), and the built-in flavors resolve the AWS
connectors they use from it. Build it once per module, with the same factory as
the service's other entrypoints:

```python
from modmex_lambda.stream.sources import SqsSource

handler = SqsSource(
    registry,
    dependency_resolver=get_dependency_resolver(),
).handle
```

See [Dependency Injection](#dependency-injection) for the container, the
lifetimes and testing.

## Event-Driven Patterns

Use stream flavors as named building blocks for common AWS Lambda event
workflows. Each flavor listens to normalized units of work (`uow`), filters by
rule, and then performs one focused job.

### Change Data Capture

Use `ChangeDataCapture` when a DynamoDB Stream represents changes in your
system of record and you want to publish domain events from those changes.

Typical flow:

```text
DynamoDB table -> DynamoDB Stream -> ChangeDataCapture -> EventBridge
```

For example, an inserted `USER` item can become a `user-created` event. This is
useful when your write model is DynamoDB and other services should react without
calling the writer directly.

```python
from modmex_lambda.stream.flavors.cdc import ChangeDataCapture
from modmex_lambda.stream.rules_registry import RulesRegistry
from modmex_lambda.stream.sources import DynamoDBSource


def to_thing_created(uow):
    thing = uow["event"]["raw"]["new"]
    return {
        "id": thing["id"],
        "type": "thing-created",
        "timestamp": uow["event"]["timestamp"],
        "partition_key": thing["id"],
        "thing": {
            "id": thing["id"],
            "name": thing["name"],
        },
    }


registry = RulesRegistry().registry(
    ChangeDataCapture(
        {
            "id": "thing-cdc",
            "event_type": "THING-created",
            "to_event": to_thing_created,
        },
        publisher_options={
            "bus_name": "domain-events",
            "source": "things.write-model",
        },
    )
)

handler = DynamoDBSource(registry, concurrency=False).handle
```

### Materialize

Use `Materialize` when a service listens to domain events and updates a local
read model or projection.

Typical flow:

```text
EventBridge/Kinesis/SQS -> Materialize -> DynamoDB read model
```

For example, an `order-paid` event can update a customer summary table. You
materialize so queries stay local and fast, and each service owns the model it
needs instead of querying another service synchronously.

```python
from modmex_lambda.persistence.dynamodb import MaterializedViewMixin
from modmex_lambda.stream.flavors.materialize import Materialize
from modmex_lambda.stream.rules_registry import RulesRegistry
from modmex_lambda.stream.sources import KinesisSource


class ThingViewRepository(MaterializedViewMixin):
    discriminator = "thing"


to_update_request = ThingViewRepository.materialized_update_request_mapper()


registry = RulesRegistry().registry(
    Materialize({
        "id": "materialize-thing",
        "event_type": "thing-created",
        "to_update_request": to_update_request,
    })
)

handler = KinesisSource(registry, concurrency=False).handle
```

`MaterializedViewMixin` is a persistence helper for the common DynamoDB case:
copy the entity from `uow["event"][discriminator]`, build a `Key` with
`pk=entity["id"]` and `sk=discriminator`, add stream-compatible fields, and
protect the write with `timestamp_condition()` so older events do not overwrite
newer records. It adds stream-compatible fields such as `discriminator`,
`timestamp`, `deleted`, `latched`, `ttl`, and `awsregion` to the update
expression.

Override the hooks when the event source, key, projection, or enrichment is
different from the default:

```python
from modmex_lambda.persistence.dynamodb import MaterializedViewMixin


class ThingSearchViewRepository(MaterializedViewMixin):
    discriminator = "thing-search"
    materialized_source_name = "thing"

    def materialized_key(self, uow, thing):
        return {
            "pk": thing["tenant_id"],
            "sk": f"thing-search#{thing['id']}",
        }

    def materialized_fields(self, uow, thing):
        return {
            **super().materialized_fields(uow, thing),
            "search_text": f"{thing['name']} {thing['tenant_id']}",
        }
```

Use `DynamoDBUpdateRequestMixin.build_update_request()` directly when you already
have the key and fields but still want the standard `UpdateItem` expression and
timestamp guard.

Use `split_on` and `split_target_field` when one event updates several records,
for example one `order-created` event materializing each order item.

### Control And Orchestration

Use the control pattern when one business process depends on several events
happening over time. It is useful for sagas, process managers, and long-running
coordination without a central synchronous transaction.

The usual pieces are:

- `Collect`: stores incoming events by a correlation key.
- `Correlate`: writes secondary correlation records when one event should be
  findable by another key.
- `Evaluate`: checks collected/correlated events and emits higher-order events
  when a condition is satisfied.

Typical flow:

```text
events -> Collect -> DynamoDB control table -> Evaluate -> EventBridge
                         ^
                         |
                    Correlate
```

For example, an order saga might collect `order-created`,
`payment-authorized`, and `inventory-reserved`. Once `Evaluate` sees the
required events, it emits `order-ready-to-ship`. Downstream services can keep
reacting through EventBridge, SNS, SQS, or Kinesis.

First Lambda: listen to the event stream and collect the events by order id.

```python
from modmex_lambda.stream.flavors.collect import Collect
from modmex_lambda.stream.rules_registry import RulesRegistry
from modmex_lambda.stream.sources import KinesisSource


collect_registry = RulesRegistry().registry(
    Collect({
        "id": "collect-order-events",
        "event_type": ["order-created", "payment-authorized"],
        "correlation_key": "order.id",
        "include_raw": False,
        "expire": "order-correlation-expired",
    })
)

handler = KinesisSource(collect_registry, concurrency=False).handle
```

Second Lambda: consume the DynamoDB stream from the collection table.
`Correlate` writes correlation records and `Evaluate` checks whether the
workflow is ready.

```python
from modmex_lambda.stream.flavors.correlate import Correlate
from modmex_lambda.stream.flavors.evaluate import Evaluate
from modmex_lambda.stream.rules_registry import RulesRegistry
from modmex_lambda.stream.sources import DynamoDBSource


def order_is_ready(uow):
    types = [event["type"] for event in uow["correlated"]]
    return "order-created" in types and "payment-authorized" in types


control_registry = (
    RulesRegistry()
    .registry(Correlate({
        "id": "correlate-order",
        "event_type": ["order-created", "payment-authorized"],
        "correlation_key": "order.id",
        "correlation_key_suffix": "ready",
    }))
    .registry(Evaluate(
        {
            "id": "order-ready",
            "event_type": ["order-created", "payment-authorized"],
            "correlation_key_suffix": "ready",
            "expression": order_is_ready,
            "emit": "order-ready",
        },
        publisher_options={
            "bus_name": "domain-events",
            "source": "orders.control",
        },
    ))
)

handler = DynamoDBSource(control_registry, concurrency=False).handle
```

### Deferred Domain Events

Use `Schedule` when a process needs a durable, one-time future event: an
approval deadline, a retry window, an SLA check, or reconciliation after a
communication ends. It creates an EventBridge Scheduler entry; it does not keep
a Lambda invocation waiting.

```text
domain event -> Schedule -> EventBridge Scheduler -> EventBridge -> listener
```

The event delivered later uses the same domain-event envelope as every other
event. Give the schedule a deterministic name and client token so a duplicate
source event represents the same business deadline.

```python
from modmex_lambda.stream.flavors.schedule import Schedule
from modmex_lambda.stream.rules_registry import RulesRegistry
from modmex_lambda.stream.sources import KinesisSource

registry = RulesRegistry().registry(
    Schedule({
        "id": "schedule-script-result-deadline",
        "event_type": "communication-completed",
        "delay_minutes": 5,
        "schedule_name": lambda uow: (
            f"script-result-deadline-{uow['event']['script_run']['id']}"
        ),
        "client_token": lambda uow: (
            f"deadline-{uow['event']['script_run']['id']}"
        ),
        "to_event": lambda uow, _schedule, template: {
            **template,
            "type": "script_run-result_deadline_reached",
            "script_run": uow["event"]["script_run"],
        },
    })
)

handler = KinesisSource(registry, concurrency=False).handle
```

Set `BUS_ARN` and `SCHEDULER_ROLE_ARN`, or provide `bus_arn` and
`role_arn` in the rule. The Lambda that creates schedules needs Scheduler API
permissions; the Scheduler execution role needs `events:PutEvents` on the
target bus. `Schedule` uses `ActionAfterCompletion=DELETE`, so AWS removes a
one-time schedule after delivery.

Use `schedule_at` when the deadline is already an explicit, timezone-aware
`datetime`. Use `delay_minutes` for the common case of a relative deadline; it
is calculated from the source event's millisecond `timestamp`, not from Lambda
processing time. Declare exactly one of those fields.

If the calculated deadline has already passed when the source event is
processed, `Schedule` does not create an invalid `at(...)` schedule. It
publishes the deferred domain event immediately on the configured bus instead.

### Event Hub

EventBridge is a natural hub for domain events. Flavors like
`ChangeDataCapture`, `Evaluate`, and the publisher operator can put events on
the bus; consumers can then use `kinesis_source`, `sqs_source`, `sns_source`, or
`dynamodb_source` depending on the integration shape.

Use SNS when the target contract is topic fan-out and SQS when the target needs
durable queue semantics. Use EventBridge when events are part of the domain
language and should be routed by event type, source, account, or bus.

### Other Flavors

- `Task`: runs arbitrary business logic for matching events and can optionally
  emit a follow-up event.
- `Job`: uses a DynamoDB job record to drive paginated work and emit or update
  per-item results.
- `Expired`: consumes DynamoDB TTL `REMOVE` records and publishes expiration
  events.
- `Schedule`: schedules one standard domain event for a future time through
  EventBridge Scheduler.
- `S3`: writes objects to S3.
- `Sns`: publishes messages to SNS.
- `Update`: queries, gets, and updates DynamoDB records.

`Task` callbacks receive the current `Task` flavor instance. Use `task.rule`
for rule configuration and `task.resolve(...)` for dependencies bound by the
source or registry:

```python
from pydash import get

from modmex_lambda.stream.flavors.task import Task
from modmex_lambda.stream.rules_registry import RulesRegistry
from modmex_lambda.stream.sources import KinesisSource


class ResumeAnalyzerService:
    def analyze(self, application):
        return {
            "application_id": application["id"],
            "confidence": 0.87,
        }


def analyze_resume(uow, task):
    analyzer = task.resolve(ResumeAnalyzerService)
    return analyzer.analyze(get(uow, "event.application"))


registry = RulesRegistry().registry(
    Task({
        "id": "analyze-resume",
        "event_type": "resume-analysis-requested",
        "execute": analyze_resume,
        "emit": lambda uow, task, template: {
            **template,
            "type": "resume-analyzed",
            "application": {
                **get(uow, "event.application"),
                "analysis": uow["result"],
                "pipeline": task.rule["id"],
            },
        },
    })
)

handler = KinesisSource(registry, concurrency=False).handle
```

## Limitations

- OpenAPI/Swagger generation is not implemented.
- Async API Gateway resolver pipelines are not implemented yet.

## Model Context Protocol (MCP) Server

`modmex-lambda` implements the MCP `2026-07-28` server runtime and adapts it to
the existing Lambda HTTP resolvers or to Lambda Web Adapter. MCP is an
optional adapter; it reuses the existing dependency injection, middleware and
application lifecycle rather than introducing a parallel web framework.

In short: declare tools on an `MCPServer`, mount it on a resolver with
`include_mcp`, and resolve services in tools with `Depends()` from the app's
container.

### Basic server

An MCP server is a set of tools (and optionally resources and prompts) mounted as
one `POST` route of a resolver. Tools resolve services with the same `Depends()`
as routes:

```python
from abc import ABC, abstractmethod
from typing import Annotated, Optional

from injector import Module, provider, singleton
from modmex import BaseModel, Field
from modmex_lambda import APIGatewayHttpResolver, Depends, create_dependency_resolver
from modmex_lambda.mcp import MCPServer


class CreateOrderArgs(BaseModel):
    customer: str
    item: str
    quantity: int = 1
    note: Optional[str] = Field(default=None, description="What the customer asked for, in their words.")


class IOrderUseCase(ABC):
    @abstractmethod
    def create(self, args: CreateOrderArgs) -> dict: ...


class ServiceModule(Module):
    @singleton
    @provider
    def provide_orders(self) -> IOrderUseCase:
        return OrderUseCase()


mcp = MCPServer(name="orders", version="1.0.0")


@mcp.tool()
def create_order(args: CreateOrderArgs, orders: Annotated[IOrderUseCase, Depends()]) -> dict:
    """Create an order for a customer; answers the order's status."""
    return orders.create(args)


app = APIGatewayHttpResolver(dependency_resolver=create_dependency_resolver(ServiceModule()))
app.include_mcp(mcp, path="/orders/mcp")
handler = app.handler
```

`include_mcp` on `APIGatewayHttpResolver` and `APIGatewayRestResolver` gives the
server the app's `dependency_resolver` and `dependency_overrides`, so routes and
tools share one container and its singletons. A server built with its own
(`MCPServer(..., dependency_resolver=..., dependency_overrides=...)`) keeps them.
`LambdaWebAdapterResolver` has no container: give a streaming server its
resolver with `MCPServer(..., dependency_resolver=...)`. Build the resolver once,
at module level (see [Lifetimes](#lifetimes)).

`Depends()` works in tools. Resources and prompts receive only their URI or
prompt arguments (and `request` / `ctx`): resolve what they need inside a tool,
or from a module-level service.

Pass `allowed_origins=["https://app.example.com"]` to `include_mcp` to reject
requests whose `Origin` header is not in the list (403). MCP asks servers to
validate `Origin` against DNS-rebinding attacks; the default `None` leaves it to
the infrastructure in front of the function, and `[]` denies every browser origin.

### Tool arguments

Every parameter of a tool is one top-level argument of `tools/call`, except:

- parameters annotated with `Depends` (resolved, not sent by the client);
- the reserved names `request` (the HTTP `Request`, `None` outside HTTP),
  `context` and `ctx` (the `MCPContext`), and `self`.

The tool above takes one argument, `args`, so a client calls it with:

```json
{"name": "create_order", "arguments": {"args": {"customer": "acme", "item": "pallet"}}}
```

To take the whole input as one model, as an HTTP route takes its body, mark it
`Body()`: the model's fields are then the tool's arguments, with no wrapper.

```python
from modmex_lambda.event_handler.params import Body

@mcp.tool()
def create_order(args: Annotated[CreateOrder, Body()], orders: Annotated[IOrderUseCase, Depends()]) -> dict:
    """Create an order."""
    return orders.create(args)
```

```json
{"name": "create_order", "arguments": {"customer": "acme", "item": "pallet"}}
```

The `inputSchema` is the model's own (its `Field` descriptions included), so
the model filling it sees one flat object. A `Body()` parameter must be a model
and the tool's only input: dependencies, `request` and `ctx` still come, any
other argument belongs in the model. A tool without `Body()` keeps taking one
argument per parameter, as above.

The `inputSchema` of `tools/list` is built from the annotations (modmex models
included, with their `Field` descriptions); the tool's description is its
docstring unless `@mcp.tool(description=...)` gives one, and its name is the
function's unless `@mcp.tool(name=...)` does. Arguments are validated before the
tool runs: unknown arguments, unknown model fields and missing required values
are refused. Prefer one `Body()` model with flat fields: it is the simplest
schema for a model to fill. A parameter can't be named `request`.

`ctx: MCPContext` gives the tool's `name`, its validated `arguments`, the
request's `context`, and in streaming transports `ctx.progress` (report
progress) and `ctx.cancelled`.

### Results and errors

| The tool | The client gets |
|---|---|
| returns a value (dict, model, list, string) | a result with one text content: the value as JSON (a string as is) |
| returns `{"content": ..., "structuredContent": ..., "isError": ...}` | that result: `content` (a string or content blocks), `structuredContent` when given, `isError` |
| raises `MCPError("...")` | a JSON-RPC error with that message |
| raises `ValueError` | a JSON-RPC "invalid params" error with its message (argument validation uses it) |
| raises anything else | a JSON-RPC "Internal server error"; the exception is logged |

When the caller is a model, answer a refusal it should read and act on as a
result with `isError: true`: a JSON-RPC error usually reaches the model as a
failed call, not as an answer.

```python
@mcp.tool()
def book(args: BookArgs, loads: Annotated[ILoadUseCase, Depends()]) -> dict:
    """Book a load for a truck."""
    if not loads.is_open(args.load_id):
        return {"content": "The load is no longer available.", "isError": True}
    return loads.book(args)
```

### Choosing the resolver

Choose the resolver from the AWS transport and whether the function must
stream the HTTP response:

| AWS transport | Response mode | Resolver | Entrypoint behavior |
|---|---|---|---|
| API Gateway HTTP API v2 | buffered | `APIGatewayHttpResolver` | `handler(event, context)` |
| API Gateway REST API v1 | buffered | `APIGatewayRestResolver` | `handler(event, context)` |
| Lambda Function URL | buffered | `APIGatewayHttpResolver` | `handler(event, context)` |
| API Gateway REST API v1 | incremental streaming | `LambdaWebAdapterResolver` | `handler.run()` |
| Lambda Function URL | incremental streaming | `LambdaWebAdapterResolver` | `handler.run()` |

Function URLs use the API Gateway HTTP API payload format version 2.0, which is
why `APIGatewayHttpResolver` is the correct buffered resolver for both HTTP API
and Function URL invocations. The AWS event shape is not used in streaming:
Lambda Web Adapter starts the resolver as an HTTP process and forwards HTTP
requests to its listening port.

Buffered HTTP API example:

```python
from modmex_lambda import APIGatewayHttpResolver

app = APIGatewayHttpResolver()
app.include_mcp(mcp, path="/mcp")
handler = app.handler
```

Buffered REST API example:

```python
from modmex_lambda import APIGatewayRestResolver

app = APIGatewayRestResolver()
app.include_mcp(mcp, path="/mcp")
handler = app.handler
```

Streaming example:

```python
from modmex_lambda import LambdaWebAdapterResolver

app = LambdaWebAdapterResolver()
app.include_mcp(mcp, path="/mcp")
handler = app.handler
```

For the streaming example, the deployment must start the Web Adapter process;
the `serverless-python-mcp` plugin generates that launcher automatically.
Without the plugin, the application can start the HTTP process explicitly by
calling `handler.run()`.

### Capabilities

The server supports:

- `server/discover`;
- `tools/list` and `tools/call`;
- `resources/list`, `resources/templates/list` and `resources/read`;
- `prompts/list` and `prompts/get`;
- pagination through the opaque `nextCursor` field;
- `structuredContent` in tool results;
- `resultType`, `ttlMs` and `cacheScope` metadata;
- JSON responses and buffered `text/event-stream` responses through the API
  Gateway resolvers;
- incremental SSE response streaming through `LambdaWebAdapterResolver`;
- async handlers for tools, resources and prompts in the streaming transport;
- MCP `notifications/progress` events when the client supplies a
  `progressToken`.

Resources and prompts are registered explicitly:

```python
@mcp.resource("orders://{order_id}", name="order")
def order_resource(order_id: str):
    return {"order_id": order_id}


@mcp.prompt(name="order_assistant")
def order_assistant_prompt():
    return [{
        "role": "system",
        "content": {"type": "text", "text": "Help manage orders."},
    }]
```

Tools are actions that an MCP client can invoke. Resources and prompts are
read explicitly by the client application; they are not automatically
converted into tools.

### Stateless HTTP contract

Every request uses protocol metadata in `_meta` and the modern HTTP headers:

```text
MCP-Protocol-Version: 2026-07-28
Mcp-Method: tools/call
Mcp-Name: create_order
```

The server implements the stateless `2026-07-28` HTTP contract and does not
use `initialize`, `ping` or `Mcp-Session-Id`. Requests are independent and may
be routed to any Lambda instance. If the application needs state, it must pass
an explicit handle in tool arguments or persist that state in its own
services. The runtime does not provide a session store.

### Middleware and authorization

MCP uses the existing resolver and middleware pipeline. Authentication belongs to
the route: an API Gateway authorizer (for example `aws_iam` when only your own
services call the server) or application middleware.

Capability middleware runs around tools, resources and prompts, after their
arguments were validated. It is a function `(ctx, next_middleware)`: return
`next_middleware(ctx)` to go on, or raise `MCPError` to refuse with a message.
Register it for the whole server, or for one tool:

```python
from modmex_lambda.mcp import MCPContext, MCPError


def require_customer(ctx: MCPContext, next_middleware):
    if ctx.name == "create_order" and not ctx.arguments["args"].customer:
        raise MCPError("A customer is required")
    return next_middleware(ctx)


mcp.middleware(require_customer)                 # every capability


@mcp.tool(middlewares=[require_customer])        # one tool
def create_order(args: CreateOrderArgs) -> dict:
    ...
```

`ctx.arguments` holds the validated values (models, not dicts), and
`ctx.context` the request's context (what route middleware stored).

`MCPHttpTransport` accepts `allowed_origins=[...]` when the transport should
enforce an Origin allowlist itself. Leaving it as `None` explicitly delegates
Origin validation to API Gateway, WAF, or application middleware.

### Testing tools

`MCPServer.handle` takes a JSON-RPC request and needs no HTTP event, so a tool is
tested through the protocol with the real resolver (mock only the AWS clients and
third parties):

```python
from modmex_lambda.mcp import MCP_PROTOCOL_VERSION


def call(name: str, arguments: dict):
    return mcp.handle({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": name,
            "arguments": arguments,
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": MCP_PROTOCOL_VERSION,
                "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
                "io.modelcontextprotocol/clientCapabilities": {},
            },
        },
    })


def test_an_order_is_received():
    mcp.dependency_resolver = create_dependency_resolver(ServiceModule())
    response = call("create_order", {"args": {"customer": "acme", "item": "pallet"}})
    assert response.error is None
    assert response.result["isError"] is False
```

To replace a service, set `app.dependency_overrides[IOrderUseCase] = ...` on the
app that mounted the server, or build the server with its own
`dependency_overrides` (see [Overrides in tests](#overrides-in-tests)). Test the
HTTP route (authorizer context, Origin) through `app.handler` with an API Gateway
event.

### Transport boundary

This section applies to `APIGatewayRestResolver` and
`APIGatewayHttpResolver`. JSON is the normal response mode, and the MCP HTTP
transport can return a buffered SSE representation when the client requests
`text/event-stream`. These resolvers do not provide incremental Lambda
response streaming or a long-lived bidirectional connection.

For incremental response streaming, use `LambdaWebAdapterResolver` together
with the `serverless-python-mcp` deployment plugin described below. This is a
separate host adapter because Lambda Web Adapter owns the HTTP process and the
response stream; the MCP server and capabilities remain the same. The
streaming transport executes tools, resources and prompts through the async
dispatcher, so all three capability types may use `async def` handlers.

When a tool reports progress, the client must send a `progressToken` in
`params._meta`. The server emits standard MCP JSON-RPC progress notifications
before the final result. Without a token, progress reports are not emitted to
the client.

Streaming responses include `Cache-Control: no-cache`,
`Connection: keep-alive`, and `X-Accel-Buffering: no`. The Lambda Web Adapter
and the upstream client still control the lifetime of the connection; this
integration does not provide a durable session or bidirectional subscription.
Malformed requests and protocol/header validation failures are returned as
ordinary JSON error responses, even when the client advertises SSE. Successful
streaming responses use SSE framing, with the final JSON-RPC response as the
last event.

MCP request/response features such as pagination, `structuredContent`, MRTR
result handling, resources and prompts are part of the protocol implementation
and are independent of whether the response is buffered or streamed. Long-
lived subscriptions and server-push notification sessions are not provided by
these Lambda integrations.

### Serverless deployment and response streaming

For Serverless Framework deployments, use the companion npm plugin
[`serverless-python-mcp`](https://www.npmjs.com/package/serverless-python-mcp).
The plugin synthesizes the Lambda functions and transport resources from
`custom.pythonMcp`; the application still owns the resolver and middleware:

```yaml
plugins:
  - serverless-python-mcp

custom:
  pythonMcp:
    servers:
      orders:
        handler: app.handler
        transport: url       # url, http, or httpApi
        streaming: true
        path: /mcp            # optional; defaults to /mcp
```

The application entrypoint is deliberately the same shape as a regular
Serverless Lambda handler:

```python
from modmex_lambda import LambdaWebAdapterResolver

from server import mcp


app = LambdaWebAdapterResolver()
app.include_mcp(mcp, path="/mcp")
handler = app.handler
```

The configured value is `module.attribute`, such as `app.handler`. For
buffered deployments Serverless invokes `handler(event, context)` directly.
For streaming deployments the plugin stages a temporary launcher that imports
the configured handler returned by `LambdaWebAdapterResolver.handler` and calls
`handler.run()`; the
launcher is removed after packaging. Application code never needs an
`if __name__ == "__main__"` block or a permanent `run.sh` file.

Transport mapping:

- `url`: Lambda Function URL;
- `http`: API Gateway REST API (v1);
- `httpApi`: API Gateway HTTP API (v2).

`streaming: true` is supported by `url` and `http`; `httpApi` is buffered-only.
With `streaming: false`, all three transports are supported. Function URL
authorizers are limited to `aws_iam` or public access. HTTP API authorizers can
be declared globally under `provider.httpApi.authorizers` and referenced by
name, or declared inline on an individual MCP server using Serverless'
compatible authorizer configuration. For `http`, authorizers are passed to the
native REST API event compiler.

The Lambda Web Adapter layer is attached only to streaming MCP functions and
is selected by the function architecture (`x86_64` or `arm64`). The plugin
uses the regional layer ARN through `AWS::Region`; it does not require a layer
entry in the service's global `provider` configuration.
