"""The software bill of materials generated from uv.lock."""

import importlib.util
import json
import tomllib
from pathlib import Path

ROOT = Path(__file__).parent.parent
spec = importlib.util.spec_from_file_location("sbom", ROOT / "scripts" / "sbom.py")
assert spec is not None and spec.loader is not None
sbom = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sbom)

LOCK_TEXT = """
[[package]]
name = "app"
version = "1.0"
source = { editable = "." }
dependencies = [{ name = "lib-a" }]

[package.dev-dependencies]
dev = [{ name = "devtool" }]

[[package]]
name = "lib-a"
version = "2.0"
source = { registry = "https://pypi.org/simple" }
dependencies = [{ name = "lib-b" }]
sdist = { url = "x", hash = "sha256:abc123" }

[[package]]
name = "lib-b"
version = "3.1"
source = { registry = "https://pypi.org/simple" }
dependencies = [{ name = "lib-a" }]

[[package]]
name = "devtool"
version = "9"
source = { registry = "https://pypi.org/simple" }
"""


def test_only_what_runs_is_listed_and_cycles_are_fine():
    lock = tomllib.loads(LOCK_TEXT)

    names = [p["name"] for p in sbom.runtime_packages(lock)]

    assert names == ["lib-a", "lib-b"]  # no devtool, no app itself


def test_components_carry_a_purl_and_the_hash_when_there_is_one():
    bom = sbom.build(tomllib.loads(LOCK_TEXT), LOCK_TEXT.encode())

    a, b = bom["components"]
    assert a["purl"] == "pkg:pypi/lib-a@2.0"
    assert a["hashes"] == [{"alg": "SHA-256", "content": "abc123"}]
    assert "hashes" not in b


def test_the_same_lock_gives_the_same_bom():
    first = sbom.build(tomllib.loads(LOCK_TEXT), LOCK_TEXT.encode())
    second = sbom.build(tomllib.loads(LOCK_TEXT), LOCK_TEXT.encode())
    other = sbom.build(tomllib.loads(LOCK_TEXT), LOCK_TEXT.encode() + b"\n")

    assert first == second
    assert first["serialNumber"] != other["serialNumber"]


def test_the_real_lock_produces_a_bom_without_dev_tools():
    raw = (ROOT / "uv.lock").read_bytes()

    bom = sbom.build(tomllib.loads(raw.decode()), raw)

    names = {c["name"] for c in bom["components"]}
    assert bom["bomFormat"] == "CycloneDX" and bom["specVersion"] == "1.6"
    assert {"fastapi", "sqlalchemy", "anthropic", "httpx2"} <= names
    assert not names & {"pytest", "ruff", "hypothesis", "ty"}
    json.dumps(bom)  # serialisable
