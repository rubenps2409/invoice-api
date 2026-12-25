"""Where browsers report what the page's Content-Security-Policy blocked.

A report means that somebody's page tried to run or load something it should not: an
injection attempt, or a mistake in a new version. The route is public (a browser sends no
token), so it believes nothing: small bodies, few per minute, and only two short, cleaned
words of each report reach the log. Full addresses never do: they can carry secrets.
"""

import json
import logging
import re
from urllib.parse import urlsplit

from fastapi import APIRouter, Request, Response, status

from invoice_api.dependencies import ClientIp
from invoice_api.services.metrics import metrics
from invoice_api.services.rate_limit import RateLimitExceeded
from invoice_api.services.request_limiter import limiter

PATH = "/csp-report"
MAX_BYTES = 16 * 1024
# Past either, reports are dropped, and counted. The share of each client is what keeps one
# from using up the total to hide the reports of the others.
_MAX_PER_MINUTE = 60
_MAX_PER_MINUTE_AND_CLIENT = 10
_MAX_PER_REQUEST = 10
_UNSAFE = re.compile(r"[^A-Za-z0-9.:_-]")

logger = logging.getLogger("invoice_api.csp")
router = APIRouter()


def _clean(value: object, length: int) -> str:
    return _UNSAFE.sub("", value[:length]) if isinstance(value, str) else ""


def _origin(value: object) -> str:
    """`inline`, `eval`, or the host of an address, without its path or query."""
    if not isinstance(value, str) or len(value) > 2000:
        return ""
    try:
        return _clean(urlsplit(value).hostname or value.split(":")[0], 100)
    except ValueError:
        return ""


def _violations(body: bytes) -> list[tuple[str, str]]:
    """(directive, what was blocked), from either format that browsers use."""
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return []
    if isinstance(data, dict) and isinstance(data.get("csp-report"), dict):  # report-uri
        report = data["csp-report"]
        directive = report.get("effective-directive") or report.get("violated-directive")
        return [(_clean(directive, 40), _origin(report.get("blocked-uri")))]
    if not isinstance(data, list):
        return []
    reports = [  # report-to
        item["body"]
        for item in data[:_MAX_PER_REQUEST]
        if isinstance(item, dict)
        and item.get("type") == "csp-violation"
        and isinstance(item.get("body"), dict)
    ]
    return [
        (_clean(r.get("effectiveDirective"), 40), _origin(r.get("blockedURL")))
        for r in reports
    ]


@router.post(PATH, status_code=status.HTTP_204_NO_CONTENT)
async def report_csp_violation(request: Request, ip: ClientIp) -> Response:
    try:
        limiter.hit(f"csp-report:{ip}", _MAX_PER_MINUTE_AND_CLIENT)
        limiter.hit("csp-report", _MAX_PER_MINUTE)
    except RateLimitExceeded:
        metrics.count_dropped_csp_report()
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    for directive, blocked in _violations(await request.body()):
        metrics.count_csp_violation()
        logger.warning("csp violation: %s blocked %s", directive or "?", blocked or "?")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
