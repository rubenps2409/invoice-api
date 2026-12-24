"""GET /api/v1/metrics (off unless METRICS_TOKEN is set) and /.well-known/security.txt."""

from pydantic import SecretStr

from invoice_api.config import settings
from invoice_api.services.metrics import Metrics, metrics

TOKEN = "t" * 32
URL = "/api/v1/metrics"


def test_observations_become_counters_and_a_cumulative_histogram():
    m = Metrics()
    m.observe("GET", "/invoices/{invoice_id}", 200, 0.02)
    m.observe("GET", "/invoices/{invoice_id}", 404, 0.6)

    text = m.render()

    assert (
        'invoice_api_http_requests_total{method="GET",route="/invoices/{invoice_id}",'
        'status="2xx"} 1'
    ) in text
    assert 'status="4xx"} 1' in text
    assert 'le="0.05"} 1' in text
    assert 'le="1.0"} 2' in text
    assert 'le="+Inf"} 2' in text
    assert "_count{" in text and "_sum{" in text


def test_a_label_value_is_escaped():
    m = Metrics()
    m.observe("GET", 'a"b\nc', 200, 0.001)

    assert 'route="a\\"b\\nc"' in m.render()


async def test_metrics_do_not_exist_without_a_token_setting(client):
    assert (await client.get(URL)).status_code == 404


async def test_metrics_need_the_right_bearer_token(client, monkeypatch):
    monkeypatch.setattr(settings, "METRICS_TOKEN", SecretStr(TOKEN))

    assert (await client.get(URL)).status_code == 401
    assert (await client.get(URL, headers={"Authorization": "Bearer nope"})).status_code == 401
    ok = await client.get(URL, headers={"Authorization": f"Bearer {TOKEN}"})
    assert ok.status_code == 200
    assert ok.headers["content-type"].startswith("text/plain")


async def test_a_real_request_shows_up_with_its_route_template(client, monkeypatch):
    monkeypatch.setattr(settings, "METRICS_TOKEN", SecretStr(TOKEN))
    metrics.reset()

    await client.get("/api/v1/invoices/123")
    body = (await client.get(URL, headers={"Authorization": f"Bearer {TOKEN}"})).text

    assert 'route="/invoices/{invoice_id}"' in body
    assert "/123" not in body


def test_a_short_metrics_token_is_refused():
    import pytest
    from pydantic import ValidationError

    from invoice_api.config import Settings

    with pytest.raises(ValidationError, match="METRICS_TOKEN"):
        Settings(METRICS_TOKEN="short")  # ty: ignore[missing-argument]


async def test_security_txt_is_only_published_when_a_contact_is_configured(client):
    assert (await client.get("/.well-known/security.txt")).status_code == 404


async def test_security_txt_lists_the_contact(monkeypatch):
    from httpx import ASGITransport, AsyncClient

    from invoice_api.config import Environment
    from invoice_api.main import create_app

    monkeypatch.setattr(settings, "SECURITY_CONTACT", "mailto:security@example.com")
    app = create_app(Environment.DEVELOPMENT)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        response = await c.get("/.well-known/security.txt")

    assert response.status_code == 200
    assert "Contact: mailto:security@example.com" in response.text
    assert "Expires: " in response.text
