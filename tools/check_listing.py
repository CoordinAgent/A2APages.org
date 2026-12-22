#!/usr/bin/env python3
"""Check agent listing files: python3 tools/check_listing.py agents/NAME.json [...]

A listing is a small JSON file. This tool checks the file's shape, then loads the agent's public card with
check_agent_card and reports what it found. It does not judge whether an agent is good or safe.
"""
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_agent_card  # noqa: E402

REQUIRED = ("name", "card_url")
OPTIONAL = ("note",)
REGISTRY_HOST = "a2a-registry.org"


def problems(data: object) -> list[str]:
    """What is wrong with one listing, as plain sentences; empty when the shape is fine."""
    if not isinstance(data, dict):
        return ["the file must hold one JSON object"]
    found = []
    for key in REQUIRED:
        if not isinstance(data.get(key), str) or not data[key].strip():
            found.append(f"'{key}' is required and must be text")
    for key in data:
        if key not in REQUIRED + OPTIONAL:
            found.append(f"'{key}' is not a field of a listing")
    if isinstance(data.get("name"), str) and len(data["name"]) > 80:
        found.append("'name' is longer than 80 characters")
    if "note" in data and not isinstance(data["note"], str):
        found.append("'note' must be text")
    if isinstance(data.get("note"), str) and len(data["note"]) > 200:
        found.append("'note' is longer than 200 characters")
    for key in ("card_url", "registry_url"):
        value = data.get(key)
        if isinstance(value, str) and urlsplit(value).scheme != "https":
            found.append(f"'{key}' must be an https address")
    if "registry_url" in REQUIRED and isinstance(data.get("registry_url"), str):
        host = urlsplit(data["registry_url"]).hostname or ""
        if host != REGISTRY_HOST and not host.endswith("." + REGISTRY_HOST):
            found.append(f"'registry_url' must be on {REGISTRY_HOST}")
    return found


def check_file(path: Path) -> dict:
    """Shape check, then the live card check, for one listing file."""
    result = {"file": str(path), "ok": False}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        result["problems"] = [f"cannot read the file as JSON: {error}"]
        return result
    shape = problems(data)
    if shape:
        result["problems"] = shape
        return result
    card = check_agent_card.check(data["card_url"])
    result["card"] = card
    if "registry_url" in REQUIRED:
        reply = check_agent_card.fetch(data["registry_url"])
        result["registry_page_loads"] = reply.get("status") == 200
    result["ok"] = card.get("valid_json", False) and not card.get("missing_fields") and result.get("registry_page_loads", True)
    return result


if __name__ == "__main__":
    results = [check_file(Path(name)) for name in sys.argv[1:]]
    for line in results:
        print(json.dumps(line, ensure_ascii=False))
    sys.exit(0 if all(line["ok"] for line in results) else 1)
