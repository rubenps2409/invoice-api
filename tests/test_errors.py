"""Every error carries a stable `code` next to its `detail`."""

import re
from pathlib import Path

import pytest

import invoice_api
from invoice_api.config import settings
from invoice_api.errors import ErrorCode
from invoice_api.main import _STATIC_DIR
from tests.conftest import PASSWORD, create_user

SOURCE = Path(invoice_api.__file__).parent


async def _code(client, method: str, path: str, status_code: int, **kwargs) -> str:
    response = await client.request(method, f"/api/v1{path}", **kwargs)
    assert response.status_code == status_code, response.text
    assert response.json()["detail"]
    return response.json()["code"]


@pytest.mark.parametrize(
    ("method", "path", "status_code", "code"),
    [
        ("GET", "/nothing-here", 404, "not_found"),
        ("DELETE", "/features", 405, "method_not_allowed"),
        ("GET", "/invoices", 401, "not_authenticated"),
        ("POST", "/auth/register", 422, "validation_error"),
        ("POST", "/auth/verify-email", 422, "validation_error"),
    ],
)
async def test_errors_of_the_framework_have_a_code(client, method, path, status_code, code):
    assert await _code(client, method, path, status_code) == code


async def test_wrong_login_and_taken_email(client):
    await create_user(client, "a@example.com")
    form = {"username": "a@example.com", "password": "wrong-password-1"}
    account = {"email": "a@example.com", "password": PASSWORD}

    wrong = await _code(client, "POST", "/auth/login", 401, data=form)
    taken = await _code(client, "POST", "/auth/register", 409, json=account)

    assert (wrong, taken) == ("invalid_credentials", "email_taken")


async def test_each_unique_constraint_of_a_supplier_has_its_own_code(client, headers_a):
    async def add(name, tax_id, status_code):
        return await client.post(
            "/api/v1/suppliers", json={"name": name, "tax_id": tax_id}, headers=headers_a
        )

    assert (await add("Acme", "B12345674", 201)).status_code == 201

    assert (await add("Acme", "A58818501", 409)).json()["code"] == "duplicate_supplier"
    assert (await add("Other", "B12345674", 409)).json()["code"] == "duplicate_tax_id"


async def test_invoice_errors_can_be_told_apart(
    client, headers_a, make_supplier, make_invoice
):
    supplier = await make_supplier(headers_a)
    invoice = await make_invoice(headers_a, supplier["id"])
    body = {
        "number": invoice["number"],
        "supplier_id": supplier["id"],
        "base_amount": "1.00",
        "tax_amount": "0.00",
        "total_amount": "1.00",
        "issue_date": "2026-03-15",
    }
    url = f"/invoices/{invoice['id']}"

    async def code(method, path, status_code, **kwargs):
        return await _code(client, method, path, status_code, headers=headers_a, **kwargs)

    assert await code("POST", "/invoices", 409, json=body) == "duplicate_invoice"
    body["supplier_id"] = supplier["id"] + 999
    assert await code("POST", "/invoices", 422, json=body) == "unknown_supplier"
    assert await code("GET", "/invoices/999999", 404) == "not_found"
    assert await code("PATCH", url, 422, json={"category_id": 999999}) == "unknown_category"
    assert await code("PATCH", url, 422, json={"total_amount": "5.00"}) == "invalid_amounts"
    assert await code("PATCH", url, 422, json={"due_date": "2020-01-01"}) == "invalid_due_date"
    assert await code("GET", "/invoices?after=zzz", 422) == "invalid_cursor"
    assert await code("GET", "/invoices?after=zzz&skip=1", 422) == "invalid_cursor"
    assert await code("GET", "/invoices?min_total=5&max_total=1", 422) == "invalid_filter"
    assert await code("DELETE", f"/suppliers/{supplier['id']}", 409) == "in_use"

    await client.patch(f"/api/v1{url}", json={"status": "cancelled"}, headers=headers_a)
    assert await code("PATCH", url, 409, json={"status": "paid"}) == "invalid_status_change"


async def test_a_problem_document_carries_the_code_too(client):
    response = await client.get(
        "/api/v1/invoices", headers={"Accept": "application/problem+json"}
    )

    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "not_authenticated"
    assert response.headers["www-authenticate"] == "Bearer"


async def test_a_missing_model_key_is_an_error_like_the_others(client, headers_a, monkeypatch):
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", None)
    request = {"json": {"text": "An invoice"}, "headers": dict(headers_a)}

    plain = await client.post("/api/v1/invoices/extract", **request)
    request["headers"]["Accept"] = "application/problem+json"
    problem = await client.post("/api/v1/invoices/extract", **request)

    assert plain.status_code == problem.status_code == 503
    assert plain.json()["code"] == problem.json()["code"] == "extraction_not_configured"
    assert problem.headers["content-type"] == "application/problem+json"


def test_no_route_raises_an_error_without_a_code():
    offenders = [
        path.name
        for path in SOURCE.rglob("*.py")
        if path.name != "errors.py"
        and re.search(r"\bHTTPException\(", path.read_text(encoding="utf-8"))
    ]

    assert offenders == []


@pytest.mark.parametrize(
    "table", sorted(_STATIC_DIR.glob("strings-*.js")), ids=lambda p: p.stem
)
def test_the_page_only_translates_codes_that_exist(table):
    source = table.read_text(encoding="utf-8")
    block = re.search(r"\n  errorCodes: \{\n(.*?)\n  \},", source, re.S)
    assert block is not None

    keys = set(re.findall(r"^    (\w+):", block.group(1), re.M))

    assert keys and keys <= set(ErrorCode)


@pytest.mark.parametrize("accept", ["application/json", "application/problem+json"])
async def test_a_body_with_thousands_of_mistakes_gets_a_short_answer(
    client, headers_a, accept
):
    body = {f"wrong{i}": 1 for i in range(5_000)}

    response = await client.post(
        "/api/suppliers", json=body, headers={**headers_a, "Accept": accept}
    )

    assert response.status_code == 422
    errors = response.json()["errors" if "problem" in accept else "detail"]
    assert len(errors) == 20


@pytest.mark.parametrize("prefix", ["/api", "/api/v1"])
@pytest.mark.parametrize("form", ["register", "forgot-password", "reset-password"])
async def test_the_forms_without_an_account_take_small_bodies_only(client, prefix, form):
    response = await client.post(f"{prefix}/auth/{form}", json={"email": "x" * 9_000})

    assert response.status_code == 413


@pytest.mark.parametrize("accept", ["application/json", "application/problem+json"])
@pytest.mark.parametrize("password", ['"short"', r'"\ud800 and a long one"', "NaN"])
async def test_a_refused_value_is_not_sent_back(client, accept, password):
    response = await client.post(
        "/api/auth/register",
        content=f'{{"email": "a@example.com", "password": {password}}}',
        headers={"Content-Type": "application/json", "Accept": accept},
    )

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "validation_error"
    (error,) = body["errors"] if "errors" in body else body["detail"]
    assert set(error) == {"type", "loc", "msg"} and error["loc"] == ["body", "password"]
