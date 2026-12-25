"""The public endpoint for Content-Security-Policy reports believes nothing it is sent."""

import json

import pytest

from invoice_api.services.metrics import metrics
from tests.conftest import make_client

URL = "/api/v1/csp-report"


async def send(client, body, content_type="application/csp-report"):
    content = body if isinstance(body, bytes) else json.dumps(body)
    return await client.post(URL, content=content, headers={"Content-Type": content_type})


def logged(caplog):
    return [r.getMessage() for r in caplog.records if r.name == "invoice_api.csp"]


async def test_the_page_tells_the_browser_where_to_report(client):
    headers = (await client.get("/")).headers

    assert f"report-uri {URL}; report-to csp" in headers["content-security-policy"]
    assert headers["reporting-endpoints"] == f'csp="{URL}"'


async def test_a_classic_report_is_logged_without_the_address(client, caplog):
    report = {
        "document-uri": "https://app.example/#/reset-password?token=secret",
        "effective-directive": "script-src-elem",
        "blocked-uri": "https://evil.example/x.js?token=secret",
    }

    response = await send(client, {"csp-report": report})

    assert response.status_code == 204
    assert logged(caplog) == ["csp violation: script-src-elem blocked evil.example"]


async def test_a_reporting_api_report_is_logged_and_counted(client, caplog):
    metrics.reset()
    body = {"effectiveDirective": "script-src-attr", "blockedURL": "inline"}

    await send(
        client,
        [{"type": "csp-violation", "body": body}, {"type": "deprecation", "body": {}}],
        "application/reports+json",
    )

    assert logged(caplog) == ["csp violation: script-src-attr blocked inline"]
    assert "invoice_api_csp_violations_total 1" in metrics.render()


async def test_a_report_cannot_fake_a_log_line(client, caplog):
    report = {"effective-directive": "x\nERROR fake", "blocked-uri": "a\r\nb"}

    await send(client, {"csp-report": report})

    (line,) = logged(caplog)
    assert "\n" not in line and "\r" not in line


@pytest.mark.parametrize(
    "body",
    [b"", b"not json", b"[1, null]", b'{"csp-report": 5}', b"[" * 10_000, b"\xff\xfe", b"7"],
)
async def test_garbage_is_ignored(client, caplog, body):
    assert (await send(client, body)).status_code == 204
    assert logged(caplog) == []


async def test_a_big_body_is_refused(client):
    assert (await send(client, b"x" * 20_000)).status_code == 413


REPORT = {"csp-report": {"effective-directive": "img-src", "blocked-uri": "data"}}


async def test_a_flood_from_one_client_does_not_hide_the_reports_of_the_others(client, caplog):
    metrics.reset()
    for _ in range(70):
        assert (await send(client, REPORT)).status_code == 204
    assert len(logged(caplog)) == 10
    assert "invoice_api_csp_reports_dropped_total 60" in metrics.render()

    async with make_client(("203.0.113.9", 5000)) as other:
        await send(other, REPORT)

    assert len(logged(caplog)) == 11


async def test_a_flood_from_many_clients_is_dropped(client, caplog):
    for i in range(70):
        async with make_client((f"203.0.113.{i}", 5000)) as other:
            await send(other, REPORT)

    assert len(logged(caplog)) == 60
