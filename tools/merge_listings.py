#!/usr/bin/env python3
"""Merge listing pull requests that pass our own check; leave everything else for a person.

Run on a timer by the server (nothing here needs a model). For each open pull request into main it decides one of:
  merge  - the change between the current main and the request's head is exactly one new file, agents/<name>.json, a small regular
           git file (not a link); the file's content, read as data from GitHub and checked here with this repository's own
           check_listing from main, passes; and the request is still open, not a draft, and still at that head when merged;
  fail   - the same shape, but the listing does not pass: one plain comment says why, the request stays open;
  person - anything else (more files, other paths, a changed or removed listing, a draft, a link): not touched, listed in the report.
It does not depend on GitHub Actions runs at all, so a request from a fork is handled like any other and a queue of listings is
handled one after another (each pass re-reads main). The merge is pinned to the head that was judged. A failure on one request is
reported and never stops the others. No limit on volume.
Usage: merge_listings.py [--dry] [--repo OWNER/NAME] [--report FILE]   (run from a checkout of main; gh signed in with write access)
"""
import argparse
import base64
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_listing  # noqa: E402

REPO = "CoordinAgent/A2APages.org"
BRANCH = "main"
LOCK_PATH = "/var/lock/merge_listings.lock"
LISTING_PATH = re.compile(r"agents/[A-Za-z0-9._-]+\.json")
MAX_LISTING_BYTES = 10_000
MARKER = "<!-- listing-check-failed"
FAIL_TEXT = ("The automatic check did not pass for this listing, so it has not been merged. What it found:\n\n```\n{detail}\n```\n"
             "Fix the file and push the change; the check runs again on the next pass.")


def gh(*args: str, payload: dict | None = None) -> dict | list | None:
    """One gh api call; returns the parsed JSON (None for an empty answer). A failure raises with gh's own message."""
    done = subprocess.run(["gh", "api", *args], input=json.dumps(payload) if payload is not None else None,
                          capture_output=True, text=True, check=False)
    if done.returncode:
        raise RuntimeError(f"{' '.join(args)[:80]}: {(done.stderr or done.stdout).strip()[-200:]}")
    return json.loads(done.stdout) if done.stdout.strip() else None


def gh_all(path: str, key: str | None = None) -> list:
    """Every item of a paginated list (the whole result, however long), read page by page; key names the list inside an object answer."""
    items: list = []
    page = 1
    while True:
        answer = gh(f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}") or ([] if key is None else {})
        chunk = answer.get(key, []) if key else answer
        items += chunk
        if len(chunk) < 100:
            return items
        page += 1


def decide(pr: dict, files: list[dict], total_files: int, blob: dict | None, check: str | None) -> tuple[str, str]:
    """(verdict, reason) for one pull request. files are the changes from main to the head; blob is the file at the head
    (its git tree entry: type, mode, size and sha, which must match the change);
    check is the listing check's verdict: success or failure."""
    if pr.get("draft"):
        return "person", "the request is a draft"
    if pr["base"]["ref"] != BRANCH:
        return "person", f"it is not aimed at {BRANCH}"
    if total_files != 1 or len(files) != 1:
        return "person", f"it changes {total_files} files, not exactly one listing file"
    one = files[0]
    if not LISTING_PATH.fullmatch(one["filename"]):
        return "person", f"it changes {one['filename']!r}, which is not a listing file"
    if one["status"] != "added":
        return "person", f"it {one['status']} an existing listing ({one['filename']})"
    if (not blob or blob.get("type") != "blob" or blob.get("mode") != "100644" or not blob.get("sha") or blob.get("sha") != one.get("sha")
            or blob.get("size", MAX_LISTING_BYTES + 1) > MAX_LISTING_BYTES):
        return "person", "the listing is not a small regular file (a link or an unknown entry is left to a person)"
    if check == "success":
        return "merge", "the automatic check passed"
    if check in (None, ""):
        return "wait", "the automatic check has not finished"
    return "fail", f"the listing check ended {check}"


def listing_check(repo: str, blob_sha: str) -> tuple[str, str]:
    """Check one listing the way this repository's own tool does, reading the file as data: ("success", "") or ("failure", why)."""
    blob = gh(f"repos/{repo}/git/blobs/{blob_sha}") or {}
    if blob.get("encoding") != "base64":
        return "failure", "the file could not be read"
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "listing.json"
        path.write_bytes(base64.b64decode(blob.get("content", "")))
        result = check_listing.check_file(path)
    if result.get("ok"):
        return "success", ""
    card = result.get("card", {})
    why = result.get("problems") or [card.get("problem") or "the agent card did not load as valid JSON with the required fields"]
    return "failure", "; ".join(str(item) for item in why)[:400]


def judge(repo: str, number: int) -> tuple[dict, str, str, str, str]:
    """Everything decide() needs for one request, read from GitHub: (request, verdict, reason, head sha, main sha judged against)."""
    pr = gh(f"repos/{repo}/pulls/{number}")
    sha = pr["head"]["sha"]
    base = gh(f"repos/{repo}/commits/{BRANCH}")["sha"]
    compare = gh(f"repos/{repo}/compare/{base}...{sha}?per_page=100")
    files = compare.get("files", [])
    total = len(files) if len(files) < 100 else 100 + 1
    if compare.get("status") == "behind" or pr.get("mergeable") is False:
        return pr, "person", "it cannot be merged cleanly into main as it stands", sha, base
    blob = None
    if len(files) == 1 and LISTING_PATH.fullmatch(files[0]["filename"]) and files[0]["status"] == "added":
        tree = gh(f"repos/{repo}/git/trees/{sha}?recursive=1") or {}
        if tree.get("truncated") is False:
            blob = next((e for e in tree.get("tree", []) if e.get("path") == files[0]["filename"]), None)
    verdict, reason = decide(pr, files, total, blob, "success")
    if verdict == "merge":
        check, detail = listing_check(repo, blob["sha"])
        verdict, reason = decide(pr, files, total, blob, check)
        if verdict == "fail":
            reason = detail
    return pr, verdict, reason, sha, base


def run(repo: str, dry: bool) -> list[str]:
    """One pass over the open pull requests. Returns the lines of the report."""
    report = []
    me = (gh("user") or {}).get("login", "")
    for item in gh_all(f"repos/{repo}/pulls?state=open"):
        number = item["number"]
        try:
            pr, verdict, reason, sha, base = judge(repo, number)
            line = f"#{number} {pr['title'][:60]}: {verdict}, {reason}"
            if verdict == "merge" and gh(f"repos/{repo}/commits/{BRANCH}")["sha"] != base:
                verdict, line = "wait", f"#{number} {pr['title'][:60]}: wait, main moved while it was being judged; judged again next pass"
            if verdict == "merge" and not dry:
                now = gh(f"repos/{repo}/pulls/{number}")
                if now["state"] != "open" or now.get("draft") or now["head"]["sha"] != sha or now["base"]["ref"] != BRANCH:
                    report.append(f"#{number}: wait, the request changed while it was being judged; judged again next pass")
                    continue
                body = {"merge_method": "squash", "sha": sha, "commit_title": f"List {pr['title'][:60]} (#{number})"}
                gh(f"repos/{repo}/pulls/{number}/merge", "-X", "PUT", "--input", "-", payload=body)
            elif verdict == "fail" and not dry:
                comments = gh_all(f"repos/{repo}/issues/{number}/comments")
                mark = f"{MARKER} {sha} -->"
                if not any(mark in c["body"] and c["user"]["login"] == me for c in comments):
                    text = FAIL_TEXT.format(detail=reason.replace(chr(96) * 3, "'"))
                    gh(f"repos/{repo}/issues/{number}/comments", "-X", "POST", "--input", "-", payload={"body": f"{mark}\n{text}"})
        except Exception as error:  # noqa: BLE001 - whatever one request does, the rest of the queue is still handled
            line = f"#{number}: error, {type(error).__name__}: {str(error)[:150]}"
        report.append(line)
    return report


def main() -> int:
    """Parse the options, take the lock so only one pass runs at a time, run one pass, print and optionally save the report."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry", action="store_true")
    parser.add_argument("--repo", default=REPO)
    parser.add_argument("--report", default="")
    args = parser.parse_args()
    lock = os.open(LOCK_PATH, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another pass is running")
        return 0
    try:
        report = run(args.repo, args.dry)
        if args.report:
            needs = [line for line in report if ": person," in line or ": error," in line]
            Path(args.report).write_text(("\n".join(needs) or "Nothing needs a person right now.") + "\n", encoding="utf-8")
    finally:
        os.close(lock)
    print("\n".join(report) or "no open pull requests")
    return 0


if __name__ == "__main__":
    sys.exit(main())
