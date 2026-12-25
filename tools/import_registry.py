#!/usr/bin/env python3
"""Add listing files for agents that the A2A Registry's public listing names and A2A Pages does not list yet.

Run on a timer by the server (nothing here needs a model). It reads the registry's public list (at most once a day; the answer is kept
in a cache file), skips every card address already listed, and writes up to --limit new files agents/<name>.json, each with the agent's
name and card address and a note saying where it came from. It copies nothing else from the registry: the card itself is fetched later,
by us, from the agent's own site, by the job that builds the directory. Then it commits and pushes exactly the files it wrote.
Safety: one pass at a time (a lock shared with the build job), a clean checkout of main is required, commits left over from a failed push are
pushed first, a failed rebase is undone, and one odd registry entry is skipped without stopping the batch.
Usage: import_registry.py [--dry] [--limit N] [--cache FILE]   (run from a checkout of the repository)
"""
import argparse
import fcntl
import hashlib
import json
import os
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
CACHE_HOURS = 24
# Sellers restricted to the one listing they already have, by how the names of their servers begin.
RESTRICTED_HOSTS = ("sanhaoyoung821208-",)
MAX_PAGES = 60
MAX_PAGE_BYTES = 2_000_000
MAX_URL = 2000
LOCK_PATH = "/var/lock/a2a-repo.lock"
REPO = Path(__file__).resolve().parent.parent
IDENT = ["-c", "user.name=CoordinAgent", "-c", "user.email=hello@coordinagent.org"]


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
            raw = reply.read(MAX_PAGE_BYTES + 1)
        if len(raw) > MAX_PAGE_BYTES:
            raise ValueError("a registry page is larger than we accept")
        data = json.loads(raw)
        got = data.get("agents") if isinstance(data, dict) else None
        total = data.get("total") if isinstance(data, dict) else None
        if not isinstance(got, list) or not isinstance(total, int) or isinstance(total, bool) or total < 0:
            raise ValueError("the registry answered in a shape we do not know")
        agents += got
        if not got or page * 100 >= total:
            break
        time.sleep(2)
    temporary = cache.with_suffix(".tmp")
    temporary.write_text(json.dumps(agents), encoding="utf-8")
    temporary.replace(cache)
    return agents


def file_name(name: str, card_url: str, digits: int = 8) -> str:
    """agents/<slug>-<hex of the card address>.json; more digits are used when two different cards would share a name."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-") or "agent"
    return f"{slug}-{hashlib.sha1(card_url.encode()).hexdigest()[:digits]}.json"


def encodable(text: str) -> bool:
    """True when the text can be written as UTF-8 (JSON allows escaped half-characters that cannot)."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def good_address(url: object) -> bool:
    """True for a plain https address with a host, of sensible length, with no spaces or control characters."""
    if not isinstance(url, str) or not url or len(url) > MAX_URL or any(ord(ch) <= 32 or ord(ch) == 127 for ch in url) or not encodable(url):
        return False
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 - reading it raises ValueError for a bad port
    except ValueError:
        return False
    return parts.scheme == "https" and bool(parts.hostname)


def listing_for(item: dict) -> dict | None:
    """The listing file content for one registry entry, or None when it should not be listed."""
    url, name = item.get("manifestUrl"), item.get("displayName")
    if item.get("status") != "ACTIVE" or not good_address(url) or urlsplit(url).hostname.startswith(RESTRICTED_HOSTS):
        return None
    if not isinstance(name, str) or not name.strip() or not encodable(name):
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
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return found


def removed_cards(file: Path) -> set[str]:
    """Card addresses whose owners asked to be removed (one per line, # starts a comment); these are never listed again."""
    if not file.exists():
        return set()
    return {line.strip() for line in file.read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith("#")}


def free_path(folder: Path, name: str, listing: dict) -> Path:
    """A path for this listing that holds no other card: the same name with a longer hex suffix when another card already uses it."""
    for digits in (8, 12, 16, 40):
        path = folder / file_name(listing["name"], listing["card_url"], digits)
        if not path.exists():
            return path
    raise FileExistsError(name)


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    """One git command in the repository."""
    return subprocess.run(["git", *args], cwd=REPO, check=check, capture_output=True, text=True)


def ours(commit: str) -> bool:
    """True only for a commit this importer made: its author and message, and nothing but new agents/<name>.json files."""
    fields = git("show", "-s", "--format=%ae%n%s", commit).stdout.splitlines()
    subject = r"List \d+ agents named in the A2A Registry public listing"
    if len(fields) != 2 or fields[0] != "hello@coordinagent.org" or not re.fullmatch(subject, fields[1]):
        return False
    changes = [line.split("\t") for line in git("show", "--format=", "--name-status", commit).stdout.splitlines() if line]
    return bool(changes) and all(len(c) == 2 and c[0] == "A" and re.fullmatch(r"agents/[A-Za-z0-9._-]+\.json", c[1]) for c in changes)


def sync_main() -> None:
    """Require a clean checkout of main, bring it up to date and push anything left over from an earlier failed push."""
    if git("status", "--porcelain").stdout.strip():
        raise RuntimeError("the checkout has uncommitted changes; nothing was written")
    if git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip() != "main":
        raise RuntimeError("the checkout is not on main; nothing was written")
    pulled = git("pull", "-q", "--rebase", "origin", "main", check=False)
    if pulled.returncode:
        git("rebase", "--abort", check=False)
        raise RuntimeError(f"could not bring main up to date: {pulled.stderr.strip()[-200:]}")
    ahead = git("rev-list", "--reverse", "origin/main..HEAD").stdout.split()
    for commit in ahead:
        if not ours(commit):
            raise RuntimeError(f"the checkout holds a commit that is not one of the importer's ({commit[:8]}); nothing was done")
    if ahead:
        git("push", "-q", "origin", "main")


def main() -> int:
    """Write the next batch of listing files, commit and push them."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry", action="store_true")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--cache", default="/var/lib/a2a-registry-cache.json")
    args = parser.parse_args()
    lock = os.open(LOCK_PATH, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(lock)
        print("another pass is running; nothing done")
        return 0
    try:
        folder = REPO / "agents"
        if not args.dry:
            sync_main()
        batch = new_listings(fetch_registry(Path(args.cache)), listed_cards(folder) | removed_cards(REPO / "removed.txt"), args.limit)
        print(f"{len(batch)} new listings{' (dry run, nothing written)' if args.dry else ''}")
        if args.dry or not batch:
            return 0
        written: list[Path] = []
        try:
            for name, listing in batch:
                target = free_path(folder, name, listing)
                with target.open("x", encoding="utf-8") as handle:  # exclusive: a file that appeared meanwhile is never touched
                    written.append(target)
                    handle.write(json.dumps(listing, indent=1, ensure_ascii=False) + "\n")
        except Exception:
            for path in written:
                path.unlink(missing_ok=True)
            raise
        git("add", "--", *[str(path.relative_to(REPO)) for path in written])
        staged = set(git("diff", "--cached", "--name-only").stdout.split())
        expected = {str(path.relative_to(REPO)) for path in written}
        if staged != expected:
            git("reset", "-q")
            for path in written:
                path.unlink(missing_ok=True)
            raise RuntimeError(f"staged {len(staged)} paths, expected {len(expected)}; nothing committed")
        git(*IDENT, "commit", "-q", "-m", f"List {len(written)} agents named in the A2A Registry public listing")
        sync_main()
        return 0
    finally:
        os.close(lock)


if __name__ == "__main__":
    sys.exit(main())
