"""Request metrics in the Prometheus text format, with no dependency.

Counters live in this process, so with several workers each one answers for itself and the
scraper must sum them (the usual Prometheus model). Labels are the HTTP method, the route
*template* (`/invoices/{invoice_id}`, never the real id) and the status class, so their
number is bounded by the routes the code defines.
"""

import threading
from collections import defaultdict

# Seconds. Extraction takes seconds; everything else should be well under a quarter of one.
BUCKETS = (0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._requests: dict[tuple[str, str, str], int] = defaultdict(int)
            self._buckets: dict[tuple[str, str], list[int]] = {}
            self._sums: dict[tuple[str, str], float] = defaultdict(float)
            self._csp_violations = 0
            self._csp_reports_dropped = 0

    def count_csp_violation(self) -> None:
        with self._lock:
            self._csp_violations += 1

    def count_dropped_csp_report(self) -> None:
        with self._lock:
            self._csp_reports_dropped += 1

    def observe(self, method: str, route: str, status: int, seconds: float) -> None:
        with self._lock:
            self._requests[(method, route, f"{status // 100}xx")] += 1
            key = (method, route)
            counts = self._buckets.setdefault(key, [0] * (len(BUCKETS) + 1))
            for index, bound in enumerate(BUCKETS):
                if seconds <= bound:
                    counts[index] += 1
            counts[-1] += 1  # +Inf: every observation
            self._sums[key] += seconds

    def render(self) -> str:
        lines = [
            "# HELP invoice_api_http_requests_total Requests by route and status class.",
            "# TYPE invoice_api_http_requests_total counter",
        ]
        with self._lock:
            for (method, route, klass), count in sorted(self._requests.items()):
                lines.append(
                    f'invoice_api_http_requests_total{{method="{method}",route="{_esc(route)}",'
                    f'status="{klass}"}} {count}'
                )
            lines += [
                "# HELP invoice_api_http_request_duration_seconds Request duration.",
                "# TYPE invoice_api_http_request_duration_seconds histogram",
            ]
            for (method, route), counts in sorted(self._buckets.items()):
                labels = f'method="{method}",route="{_esc(route)}"'
                for bound, count in zip(BUCKETS, counts, strict=False):
                    lines.append(
                        f'invoice_api_http_request_duration_seconds_bucket{{{labels},le="{bound}"}}'
                        f" {count}"
                    )
                lines.append(
                    f'invoice_api_http_request_duration_seconds_bucket{{{labels},le="+Inf"}}'
                    f" {counts[-1]}"
                )
                lines.append(
                    f"invoice_api_http_request_duration_seconds_sum{{{labels}}} "
                    f"{self._sums[(method, route)]:.6f}"
                )
                lines.append(
                    f"invoice_api_http_request_duration_seconds_count{{{labels}}} {counts[-1]}"
                )
            lines += [
                "# HELP invoice_api_csp_violations_total Reports of blocked page content.",
                "# TYPE invoice_api_csp_violations_total counter",
                f"invoice_api_csp_violations_total {self._csp_violations}",
                "# HELP invoice_api_csp_reports_dropped_total Reports over the limit.",
                "# TYPE invoice_api_csp_reports_dropped_total counter",
                f"invoice_api_csp_reports_dropped_total {self._csp_reports_dropped}",
            ]
        return "\n".join(lines) + "\n"


def _esc(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


metrics = Metrics()
