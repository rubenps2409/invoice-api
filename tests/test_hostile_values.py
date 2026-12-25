"""Values that no person types, in every field of every documented endpoint: whatever the
answer is, it must not be a 500."""

import json
from pathlib import Path
from typing import Any

import pytest

from invoice_api.config import settings
from invoice_api.main import app
from tests.conftest import PASSWORD, create_user, login_headers

CONTRACT = json.loads(
    (Path(__file__).parent / "snapshots" / "openapi.json").read_text(encoding="utf-8")
)
# As JSON text, because Python would not write some of them: NUL, half a surrogate pair, a
# number that is not one, the ends of the calendar and of the integers.
HOSTILE = [
    r'"a\u0000b"',
    r'"\ud800"',
    "NaN",
    "1e999",
    '"0001-01-01"',
    '"9999-12-31"',
    "99999999999999999999",
    '"1E+999999"',
]
MARK = "__hostile__"
SAMPLES = {
    "password": PASSWORD,
    "current_password": PASSWORD,
    "email": "somebody@example.com",
    "currency": "EUR",
    "url": "https://hooks.example.com/x",
    "issue_date": "2026-03-15",
    "due_date": "2026-04-15",
    "username": "somebody@example.com",
}
METHODS = ("get", "post", "put", "patch", "delete")
OPERATIONS = [
    (method, path)
    for path, item in CONTRACT["paths"].items()
    for method in METHODS
    if method in item
]


def resolve(schema: dict) -> dict:
    while "$ref" in schema:
        schema = CONTRACT["components"]["schemas"][schema["$ref"].rpartition("/")[2]]
    return schema


def sample(schema: dict, name: str = "") -> Any:
    """Something the schema accepts, so that the hostile value is the only thing wrong."""
    schema = resolve(schema)
    if name in SAMPLES:
        return SAMPLES[name]
    if "anyOf" in schema:
        return sample(schema["anyOf"][0], name)
    if "enum" in schema:
        return schema["enum"][0]
    match schema.get("type"):
        case "object":
            return {k: sample(v, k) for k, v in schema.get("properties", {}).items()}
        case "array":
            return [sample(schema["items"], name)]
        case "integer" | "number":
            return 1
        case "boolean":
            return False
    return "0.00" if "pattern" in schema else "text"


def places(value: Any) -> list[tuple]:
    """The path of every value inside this one."""
    if isinstance(value, dict):
        inner = value.items()
    elif isinstance(value, list):
        inner = enumerate(value)
    else:
        return [()]
    return [(key, *rest) for key, item in inner for rest in places(item)]


def replaced(value: Any, place: tuple, new: str) -> str:
    """The JSON of `value` with `new` (JSON text) in one place."""
    copy = json.loads(json.dumps(value))
    if not place:
        return new
    target = copy
    for key in place[:-1]:
        target = target[key]
    target[place[-1]] = MARK
    return json.dumps(copy).replace(f'"{MARK}"', new)


@pytest.fixture
async def headers(client, make_supplier, make_invoice, monkeypatch):
    for limit in ("LOGIN_MAX_FAILURES_PER_IP", "EMAIL_MAX_PER_IP", "REGISTER_MAX_PER_IP"):
        monkeypatch.setattr(settings, limit, 10_000)
    monkeypatch.setattr(settings, "PASSWORD_CHECK_MAX_FAILURES", 10_000)
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", None)
    await create_user(client, "hostile@example.com")
    found = await login_headers(client, "hostile@example.com")
    supplier = await make_supplier(found)
    for number in ("1", "2"):
        await make_invoice(found, supplier["id"], number=number, issue_date="9999-12-31")
    return found


def test_every_operation_of_the_api_is_here():
    documented = {(m, p) for p, item in app.openapi()["paths"].items() for m in item}
    assert documented == set(OPERATIONS)


@pytest.mark.parametrize(("method", "path"), OPERATIONS)
async def test_no_value_makes_the_server_fail(client, headers, method, path):
    operation = CONTRACT["paths"][path][method]
    url = path
    for parameter in operation.get("parameters", []):
        if parameter["in"] == "path":
            url = url.replace("{" + parameter["name"] + "}", "1")
    requests: list[dict[str, Any]] = [{}]
    requests += [
        {"params": {parameter["name"]: json.loads(value)}}
        for parameter in operation.get("parameters", [])
        if parameter["in"] == "query"
        for value in HOSTILE
        if value != r'"\ud800"'  # no client can write it in an address
    ]
    content = resolve(operation.get("requestBody", {})).get("content", {})
    if "application/json" in content:
        body = sample(content["application/json"]["schema"])
        requests += [
            {
                "content": replaced(body, place, value),
                "headers": {"Content-Type": "application/json"},
            }
            for place in places(body)
            for value in HOSTILE
        ]
    elif "application/x-www-form-urlencoded" in content:
        body = sample(content["application/x-www-form-urlencoded"]["schema"])
        requests += [{"data": {**body, name: "a\0b"}} for name in body]

    for request in requests:
        sent = {**request, "headers": {**headers, **request.get("headers", {})}}
        response = await client.request(method, url, **sent)
        # 503: extracting needs a key that is not set here.
        assert response.status_code != 500 and response.status_code < 504, request
