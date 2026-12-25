"""Write a CycloneDX software bill of materials of what the API runs on.

    uv run python scripts/sbom.py > sbom.cdx.json

It reads uv.lock, so it needs no network and no extra tool, and lists only what ships:
the project's dependencies and what they pull in, not the development tools. The output
is the same for the same lock file (no timestamp), so it can be diffed.
"""

import json
import sys
import tomllib
import uuid
from pathlib import Path

LOCK = Path(__file__).parent.parent / "uv.lock"
_NAMESPACE = uuid.UUID("6f1b7c1e-3b0e-4a39-9a43-0d9a52a1e0f3")


def runtime_packages(lock: dict) -> list[dict]:
    """The locked packages reachable from the project without its dev group."""
    by_name = {p["name"]: p for p in lock["package"]}
    root = next(p for p in lock["package"] if p.get("source", {}).get("editable") == ".")
    seen: set[str] = set()
    pending = [dep["name"] for dep in root.get("dependencies", [])]
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        pending.extend(dep["name"] for dep in by_name[name].get("dependencies", []))
    return sorted((by_name[name] for name in seen), key=lambda p: p["name"])


def component(package: dict) -> dict:
    name, version = package["name"], package["version"]
    item = {
        "type": "library",
        "bom-ref": f"pkg:pypi/{name}@{version}",
        "name": name,
        "version": version,
        "purl": f"pkg:pypi/{name}@{version}",
    }
    digest = package.get("sdist", {}).get("hash", "")
    if digest.startswith("sha256:"):
        item["hashes"] = [{"alg": "SHA-256", "content": digest.removeprefix("sha256:")}]
    return item


def build(lock: dict, raw_lock: bytes) -> dict:
    import hashlib

    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "serialNumber": "urn:uuid:"
        + str(uuid.uuid5(_NAMESPACE, hashlib.sha256(raw_lock).hexdigest())),
        "version": 1,
        "metadata": {
            "component": {"type": "application", "name": "invoice-api", "version": "0.1.0"}
        },
        "components": [component(p) for p in runtime_packages(lock)],
    }


def main() -> None:
    raw = LOCK.read_bytes()
    json.dump(build(tomllib.loads(raw.decode()), raw), sys.stdout, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
