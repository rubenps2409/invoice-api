"""The web page: it is served next to the API without changing it, and its code keeps the
rules that make a page that shows other people's text safe."""

import gzip
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from invoice_api.errors import ErrorCode
from invoice_api.main import _STATIC_DIR
from invoice_api.normalization import printed_amounts
from invoice_api.schemas.extraction import ExtractedInvoice
from invoice_api.services.extraction import _check_total_is_printed

PAGE_FILES = sorted(_STATIC_DIR.glob("*"))
SCRIPTS = sorted(_STATIC_DIR.glob("*.js"))
LANGUAGES = [p.stem.removeprefix("strings-") for p in SCRIPTS if "strings-" in p.name]


def index_html() -> str:
    return (_STATIC_DIR / "index.html").read_text(encoding="utf-8")


# --- serving ----------------------------------------------------------------------


async def test_the_page_is_public_html_that_is_always_revalidated(client):
    response = await client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "<title>Invoice API</title>" in response.text
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("path", [p.name for p in PAGE_FILES])
async def test_every_file_of_the_page_is_served(client, path):
    response = await client.get(f"/static/{path}")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-content-type-options"] == "nosniff"


async def test_scripts_are_served_as_javascript(client):
    response = await client.get("/static/app.js")

    assert "javascript" in response.headers["content-type"]


async def test_the_api_keeps_its_own_json_404(client):
    response = await client.get("/api/does-not-exist")

    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found", "code": "not_found"}


async def test_a_path_cannot_leave_the_static_folder(client):
    for path in ("/static/../main.py", "/static/%2e%2e/main.py", "/static/..%2fmain.py"):
        assert (await client.get(path)).status_code == 404


async def test_the_interactive_docs_still_work(client):
    assert (await client.get("/docs")).status_code == 200
    assert (await client.get("/openapi.json")).status_code == 200


async def test_the_page_is_not_part_of_the_api_schema(client):
    paths = (await client.get("/openapi.json")).json()["paths"]

    assert "/" not in paths
    assert not any(path.startswith("/static") for path in paths)


# --- what the page may do ---------------------------------------------------------


async def test_the_policy_only_allows_the_pages_own_files_and_server(client):
    response = await client.get("/")

    policy = response.headers["content-security-policy"]
    directives = dict(part.strip().split(" ", 1) for part in policy.split(";") if part.strip())
    assert directives["default-src"] == "'none'"
    assert directives["script-src"] == "'self'"
    assert directives["style-src"] == "'self'"
    assert directives["connect-src"] == "'self'"
    assert directives["base-uri"] == "'none'"
    assert directives["frame-ancestors"] == "'none'"
    assert "unsafe" not in policy


async def test_the_other_security_headers_of_the_page(client):
    headers = (await client.get("/")).headers

    assert headers["permissions-policy"].startswith("camera=()")
    assert headers["cross-origin-opener-policy"] == "same-origin"
    assert headers["cross-origin-resource-policy"] == "same-origin"
    assert headers["referrer-policy"] == "no-referrer"


async def test_the_static_files_carry_the_same_headers(client):
    headers = (await client.get("/static/app.js")).headers

    assert "frame-ancestors" in headers["content-security-policy"]
    assert headers["x-content-type-options"] == "nosniff"


async def test_the_docs_do_not_get_the_pages_policy(client):
    # The Swagger UI loads its code from a CDN: the page's policy would break it.
    assert "content-security-policy" not in (await client.get("/docs")).headers


def test_the_hash_cannot_pick_something_from_object_prototype():
    app_js = (_STATIC_DIR / "app.js").read_text(encoding="utf-8")

    assert "Object.hasOwn(views" in app_js
    assert not re.search(r"in views", app_js)


def test_the_page_has_no_inline_code_or_styles():
    html = index_html()

    assert not re.search(r"<script(?![^>]*\bsrc=)", html), "inline <script>"
    assert not re.search(r"<style", html), "inline <style>"
    assert not re.search(r"\sstyle=", html), "inline style attribute"
    assert not re.search(r"\son[a-z]+\s*=", html), "inline event handler"


def test_the_page_loads_nothing_from_other_sites():
    html = index_html()
    for url in re.findall(r'(?:src|href)="([^"]+)"', html):
        assert not url.startswith(("http://", "https://", "//")), url
    for script in SCRIPTS:
        code = script.read_text(encoding="utf-8").replace("http://www.w3.org/2000/svg", "")
        assert not re.search(r"https?://", code), script.name


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_scripts_never_build_markup_from_strings(script):
    """What the API returns (a supplier's name, the text of an invoice) is untrusted. The
    scripts only create text nodes, so none of it can become HTML or code."""
    code = script.read_text(encoding="utf-8")
    code = re.sub(r"//.*", "", code)  # comments may mention the forbidden names

    for forbidden in (
        r"\.innerHTML\s*=",
        r"\.outerHTML\s*=",
        r"insertAdjacentHTML",
        r"document\.write",
        r"\beval\s*\(",
        r"new Function",
        r"setAttribute\(\s*[\"']style[\"']",
        r"createContextualFragment",
        r"\.srcdoc",
    ):
        assert not re.search(forbidden, code), f"{script.name}: {forbidden}"


def test_every_module_that_is_imported_exists():
    for script in SCRIPTS:
        for target in re.findall(r'from\s+"\./([\w.-]+)"', script.read_text(encoding="utf-8")):
            assert (Path(_STATIC_DIR) / target).is_file(), f"{script.name} imports {target}"


def test_the_page_is_packaged_with_the_code():
    # The folder sits inside the package, so a wheel installs it with the code.
    assert _STATIC_DIR.parent.name == "invoice_api"
    assert (_STATIC_DIR / "index.html").is_file()


def test_the_login_form_matches_what_the_api_expects():
    """The sign-in call sends form fields named username and password (OAuth2)."""
    auth = (_STATIC_DIR / "auth.js").read_text(encoding="utf-8")

    assert "username: credentials.email" in auth
    assert "/auth/login" in auth


# --- the languages ---------------------------------------------------------------------


def _key_shape(value, prefix=""):
    """Every key path of a strings table; a function and a string both count as a leaf."""
    if isinstance(value, dict):
        for key, child in value.items():
            yield from _key_shape(child, f"{prefix}{key}.")
    elif isinstance(value, list):
        yield f"{prefix}[{len(value)}]"
    else:
        yield prefix.rstrip(".")


def _run_module(script: str) -> Any:
    """What a script that uses the page's modules prints, as JSON."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    result = subprocess.run(
        [node, "--input-type=module", "-e", script],
        cwd=_STATIC_DIR,
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(result.stdout)


def _dump_tables() -> dict:
    imports = "".join(f"import {{{c}}} from './strings-{c}.js';" for c in LANGUAGES)
    shapes = ", ".join(f"{c}: shape({c})" for c in LANGUAGES)
    script = (
        f"{imports}"
        "const shape = (v) => typeof v === 'function' ? 'fn:' + v.length"
        " : Array.isArray(v) ? v.map(shape)"
        " : v && typeof v === 'object'"
        " ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, shape(x)]))"
        " : typeof v;"
        f"console.log(JSON.stringify({{{shapes}}}));"
    )
    return _run_module(script)


def test_every_language_has_the_same_keys_and_function_arities():
    tables = _dump_tables()

    for code in LANGUAGES:
        assert tables[code] == tables["en"], code


def test_the_page_offers_exactly_the_languages_that_have_a_file():
    source = (_STATIC_DIR / "strings.js").read_text(encoding="utf-8")
    names = (_STATIC_DIR / "ui.js").read_text(encoding="utf-8")

    assert set(re.findall(r'import\("\./strings-(\w+)\.js"\)', source)) == set(LANGUAGES)
    menu = re.search(r"const LANGUAGE_NAMES = \{(.*?)\}", names)
    assert menu is not None
    assert set(re.findall(r"(\w+):", menu.group(1))) == set(LANGUAGES)


# The server's own sentence says more than a fixed one could, or the page never gets them.
SHOWN_AS_SENT = {
    ErrorCode.VALIDATION_ERROR,
    ErrorCode.PDF_REJECTED,
    ErrorCode.INVALID_FILTER,
    ErrorCode.INVALID_CURSOR,
    ErrorCode.READ_ONLY_KEY,
    ErrorCode.METHOD_NOT_ALLOWED,
    ErrorCode.HTTP_ERROR,
}


def test_every_error_code_has_a_translation():
    translated = set(_dump_tables()["en"]["errorCodes"])

    assert translated == {code.value for code in set(ErrorCode) - SHOWN_AS_SENT}


# --- the example of the sign-in screen --------------------------------------------------


def test_the_example_of_the_sign_in_screen_is_a_valid_extraction():
    """It says what the service does, so the service has to accept it: the same schema as an
    answer of the model, and every figure printed in the text next to it."""
    samples = (_STATIC_DIR / "samples.js").read_text(encoding="utf-8")
    text = json.loads(re.findall(r'^  (".*"),$', samples, re.M)[1])
    example = samples.split("export const EXAMPLE")[1]
    assert "source: SAMPLES[1]" in example
    values = dict(re.findall(r'(\w+): "([^"]*)"', example))

    (rate,) = re.findall(
        r'rate: "([^"]*)", base_amount: "([^"]*)", tax_amount: "([^"]*)"', example
    )

    invoice = ExtractedInvoice(
        tax_lines=[dict(zip(("rate", "base_amount", "tax_amount"), rate, strict=True))],
        supplier_name=values["name"],
        supplier_tax_id=values["tax_id"],
        invoice_number=values["number"],
        **{
            name: values[name]
            for name in (
                "issue_date",
                "base_amount",
                "tax_amount",
                "withholding_amount",
                "total_amount",
                "currency",
            )
        },
    )

    _check_total_is_printed(invoice, text)
    assert invoice.tax_lines and f"{invoice.tax_lines[0].rate}%" in text
    assert {
        invoice.base_amount,
        invoice.tax_amount,
        invoice.withholding_amount,
        invoice.total_amount,
    } <= printed_amounts(text)
    for printed in (invoice.supplier_name, invoice.supplier_tax_id, invoice.invoice_number):
        assert printed in text


# --- amounts --------------------------------------------------------------------------

_TYPED = {
    "121,50": "121.50",
    "1.250,40": "1250.40",
    "1,250.40": "1250.40",
    "1 250,40": "1250.40",
    "1'250.40": "1250.40",
    "10.000": "10000",  # an amount has two decimals: the point groups the thousands
    "1.250.000": "1250000",
    "-54,45": "-54.45",
    "\u221254.45": "-54.45",
    "1250.40": "1250.40",
    "121": "121",
    # Not an amount: sent as it is, so the API says so
    "0.125": "0.125",
    "1.250.40": "1.250.40",
    "abc": "abc",
    "": "",
}


def test_an_amount_is_understood_however_it_is_typed():
    script = (
        "import {typedAmount} from './format.js';"
        f"console.log(JSON.stringify({json.dumps(list(_TYPED))}.map(typedAmount)));"
    )

    assert dict(zip(_TYPED, _run_module(script), strict=True)) == _TYPED


@pytest.mark.parametrize(
    ("language", "shown", "size"),
    [("en", "-1250.40", "2.5 MB"), ("es", "-1250,40", "2,5 MB"), ("fr", "-1250,40", "2,5 MB")],
)
def test_figures_are_written_as_the_language_does_and_read_back(language, shown, size):
    script = (
        "import {forInput, typedAmount, fileSize} from './format.js';"
        "import {setLanguage} from './strings.js';"
        f"await setLanguage('{language}');"
        "const shown = forInput('-1250.40');"
        "const size = fileSize(2.5 * 1024 * 1024);"
        "console.log(JSON.stringify([shown, typedAmount(shown), size]));"
    )

    assert _run_module(script) == [shown, "-1250.40", size]


# --- weight ---------------------------------------------------------------------------


def test_the_page_stays_light():
    """What a first visit downloads: everything but the other languages. There is no build
    step to shrink it, so a limit keeps an eye on it."""
    first_visit = [
        path
        for path in PAGE_FILES
        if not path.name.startswith("strings-") or path.name == "strings-en.js"
    ]
    raw = sum(path.stat().st_size for path in first_visit)
    compressed = sum(len(gzip.compress(path.read_bytes())) for path in first_visit)

    assert raw < 210_000
    assert compressed < 70_000


# --- look -----------------------------------------------------------------------------


def test_the_styles_keep_to_their_scale():
    """The rules at the top of styles.css. Without a check, one more 0.35rem or one more
    bold label is always reasonable by itself, and a year later nothing lines up."""
    css = (_STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    spacing = re.findall(r"^\s*(?:margin|padding|gap)[\w-]*:.*;$", css, re.M)
    steps = {float(n) for line in spacing for n in re.findall(r"(\d*\.?\d+)rem", line)}
    weights = {int(n) for n in re.findall(r"font-weight: (\d+)", css)}
    sizes = set(re.findall(r"font-size: ([\d.]+rem);", css))

    assert spacing
    assert [step for step in steps if step != 0.125 and step % 0.25] == []
    assert weights <= {400, 500, 600}
    assert sizes <= {"0.75rem", "0.8125rem", "0.875rem", "1rem", "1.25rem"}
    assert "uppercase" not in css
    assert "letter-spacing" not in css


def test_every_colour_the_styles_use_is_defined_and_used():
    css = (_STATIC_DIR / "styles.css").read_text(encoding="utf-8")

    assert set(re.findall(r"(--[\w-]+):", css)) == set(re.findall(r"var\((--[\w-]+)", css))


def test_every_text_key_the_scripts_use_exists():
    tables = _dump_tables()["en"]
    # `text.a.b.c`, stopping before a call or a dynamic part
    pattern = re.compile(r"\btext((?:\.[A-Za-z_][A-Za-z0-9_]*)+)")
    missing = []
    for script in SCRIPTS:
        if script.name.startswith("strings"):
            continue
        for match in pattern.finditer(script.read_text(encoding="utf-8")):
            node = tables
            for part in match.group(1).lstrip(".").split("."):
                if isinstance(node, dict) and part in node:
                    node = node[part]
                else:
                    # `.length` and other members of a list or a function are not keys
                    if not isinstance(node, dict):
                        break
                    missing.append(f"{script.name}: text{match.group(1)}")
                    break
    assert missing == []


def test_the_page_offers_the_same_status_transitions_as_the_api():

    from invoice_api.models.invoice import STATUS_TRANSITIONS

    source = (_STATIC_DIR / "invoice-detail.js").read_text(encoding="utf-8")
    found = re.search(r"const TRANSITIONS = (\{.*?\n\});", source, re.S)
    assert found is not None
    block = found.group(1)
    page = json.loads(re.sub(r"(\w+):", r'"\1":', re.sub(r",(\s*[}\]])", r"\1", block)))

    expected = {k.value: sorted(x.value for x in v) for k, v in STATUS_TRANSITIONS.items()}
    assert {k: sorted(v) for k, v in page.items()} == expected
