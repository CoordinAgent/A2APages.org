#!/usr/bin/env python3
"""Add listing files for agents that the A2A Registry's public listing names and A2A Pages does not list yet.

Run on a timer by the server (nothing here needs a model). It reads the registry's public list (at most once a day; the answer is kept
in a cache file), skips every card address already listed, and writes up to --limit new files agents/<name>.json, each with the agent's
name and card address and a note saying where it came from. It copies nothing else from the registry: the card itself is fetched later,
by us, from the agent's own site, by the job that builds the directory. Then it commits and pushes the files to main.
Usage: import_registry.py [--dry] [--limit N] [--cache FILE]   (run from a checkout of the repository)
"""
import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_listing  # noqa: E402

API = "https://api.a2a-registry.org/public/agents?limit=100&page={page}"
USER_AGENT = "CoordinAgent-directory/1.0 (+https://coordinagent.org; hello@coordinagent.org)"
NOTE = "Named in the A2A Registry's public listing; we fetch the card ourselves."
CACHE_HOURS = 20
MAX_PAGES = 60
REPO = Path(__file__).resolve().parent.parent


def fetch_registry(cache: Path) -> list[dict]:
    """The registry's public list of agents, from the cache when it is under CACHE_HOURS old; otherwise one polite pass over its pages."""
    if cache.exists() and time.time() - cache.stat().st_mtime < CACHE_HOURS * 3600:
        try:
            cached = json.loads(cache.read_text(encoding="utf-8"))
            if isinstance(cached, list) and cached:
                return cached
        except (OSError, ValueError):
            pass  # a damaged cache is read again from the registry
    agents: list[dict] = []
    for page in range(1, MAX_PAGES + 1):
        request = urllib.request.Request(API.format(page=page), headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=30) as reply:  # noqa: S310 - fixed https address
            data = json.load(reply)
        got = data.get("agents") if isinstance(data, dict) else None
        if not isinstance(got, list):
            raise ValueError("the registry answered in a shape we do not know")
        agents += got
        if not got or page * 100 >= data.get("total", 0):
            break
        time.sleep(2)
    cache.write_text(json.dumps(agents), encoding="utf-8")
    return agents


def file_name(name: str, card_url: str) -> str:
    """agents/<slug>-<six hex of the card address>.json, the same shape as the existing listing files."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-") or "agent"
    return f"{slug}-{hashlib.sha1(card_url.encode()).hexdigest()[:6]}.json"


def listing_for(item: dict) -> dict | None:
    """The listing file content for one registry entry, or None when it should not be listed."""
    url, name = item.get("manifestUrl"), item.get("displayName")
    if item.get("status") != "ACTIVE" or not isinstance(url, str) or not isinstance(name, str) or not name.strip():
        return None
    if urlsplit(url).scheme != "https" or any(ch in url for ch in " \n\r\t"):
        return None
    listing = {"name": " ".join(name.split())[:80], "card_url": url, "note": NOTE}
    return None if check_listing.problems(listing) else listing


def new_listings(registry: list[dict], listed: set[str], limit: int) -> list[tuple[str, dict]]:
    """Up to limit (file name, content) pairs for registry agents not yet listed; each card address once."""
    out, seen = [], set(listed)
    if limit <= 0:
        return out
    for item in registry:
        listing = listing_for(item) if isinstance(item, dict) else None
        if listing and listing["card_url"] not in seen:
            seen.add(listing["card_url"])
            out.append((file_name(listing["name"], listing["card_url"]), listing))
        if len(out) >= limit:
            break
    return out


def listed_cards(folder: Path) -> set[str]:
    """Every card address already listed in agents/*.json."""
    found = set()
    for path in folder.glob("*.json"):
        try:
            found.add(json.loads(path.read_text(encoding="utf-8"))["card_url"])
        except (OSError, ValueError, KeyError):
            continue
    return found


def main() -> int:
    """Write the next batch of listing files, commit and push them."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry", action="store_true")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--cache", default="/var/lib/a2a-registry-cache.json")
    args = parser.parse_args()
    folder = REPO / "agents"
    batch = new_listings(fetch_registry(Path(args.cache)), listed_cards(folder), args.limit)
    print(f"{len(batch)} new listings{' (dry run, nothing written)' if args.dry else ''}")
    if args.dry or not batch:
        return 0
    for name, listing in batch:
        target = folder / name
        if target.exists():
            continue
        target.write_text(json.dumps(listing, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    ident = ["-c", "user.name=CoordinAgent", "-c", "user.email=hello@coordinagent.org"]
    subprocess.run(["git", "add", "--", *[f"agents/{name}" for name, _ in batch]], cwd=REPO, check=True)
    message = f"List {len(batch)} agents named in the A2A Registry public listing"
    subprocess.run(["git", *ident, "commit", "-q", "-m", message], cwd=REPO, check=True)
    subprocess.run(["git", "pull", "-q", "--rebase", "origin", "main"], cwd=REPO, check=True)
    subprocess.run(["git", "push", "-q", "origin", "main"], cwd=REPO, check=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
