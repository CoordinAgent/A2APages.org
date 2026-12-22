#!/usr/bin/env python3
"""Merge listing pull requests that pass the automatic check; leave everything else for a person.

Run on a timer by the server (nothing here needs a model). For each open pull request into main it decides one of:
  merge  - the change between the current main and the request's head is exactly one new file, agents/<name>.json (a plain
           file, not a link), and the repository's checks workflow, run by GitHub for that exact head, passed, including its
           step that checks the listing;
  fail   - the same shape, but the check failed: one plain comment is left, the request stays open;
  wait   - the same shape, the check has not finished;
  person - anything else (more files, other paths, a changed or removed listing, a draft, a link, a check run GitHub is holding
           for a person to approve): not touched, listed in the report. This script never approves a held run: a request's check
           runs from the request's own merge commit, so only a person may decide to run it.
The merge is pinned to the head that was judged. A failure on one request is reported and never stops the others. No limit on volume.
Usage: merge_listings.py [--dry] [--repo OWNER/NAME] [--report FILE]   (needs the gh command signed in with write access)
"""
import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO = "CoordinAgent/A2APages.org"
BRANCH = "main"
LOCK_PATH = "/var/lock/merge_listings.lock"
WORKFLOW_PATH = ".github/workflows/checks.yml"
LISTING_STEP = "Check the listings this pull request adds or changes"
LISTING_PATH = re.compile(r"agents/[A-Za-z0-9._-]+\.json")
MAX_LISTING_BYTES = 10_000
MARKER = "<!-- listing-check-failed -->"
FAIL_COMMENT = (MARKER + "\nThe automatic check did not pass for this listing, so it has not been merged. "
                "Open the failed check on this page to see the reason, fix the file, and push the change; the check runs again by itself.")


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
    check is the checks workflow's verdict: success, failure, or None while it is not finished."""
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
    if (not blob or blob.get("type") != "blob" or blob.get("mode") != "100644" or blob.get("sha") != one.get("sha")
            or blob.get("size", MAX_LISTING_BYTES + 1) > MAX_LISTING_BYTES):
        return "person", "the listing is not a small regular file (a link or an unknown entry is left to a person)"
    if check == "action_required":
        return "person", "GitHub is holding its check run until a person approves it"
    if check == "success":
        return "merge", "the automatic check passed"
    if check in (None, ""):
        return "wait", "the automatic check has not finished"
    return "fail", f"the automatic check ended {check}"


def check_verdict(runs: list[dict], jobs_for) -> str | None:  # noqa: ANN001
    """The checks workflow's verdict for one head from its pull_request runs (newest by creation wins; any unfinished run means not yet).
    jobs_for(run_id) returns that run's jobs; success also needs the listing step itself to have succeeded, not been skipped."""
    mine = [r for r in runs if r.get("path") == WORKFLOW_PATH and r.get("event") == "pull_request"]
    if any(r["conclusion"] == "action_required" for r in mine):
        return "action_required"
    if not mine or any(r["status"] != "completed" for r in mine):
        return None
    newest = max(mine, key=lambda r: r["created_at"])
    if newest["conclusion"] != "success":
        return newest["conclusion"] or "failure"
    steps = [s for job in jobs_for(newest["id"]) for s in job.get("steps", []) if s["name"] == LISTING_STEP]
    return "success" if steps and all(s["conclusion"] == "success" for s in steps) else "failure"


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
        if not tree.get("truncated"):
            blob = next((e for e in tree.get("tree", []) if e.get("path") == files[0]["filename"]), None)
    runs = gh_all(f"repos/{repo}/actions/runs?head_sha={sha}&event=pull_request", "workflow_runs")
    runs = [r for r in runs if r["head_sha"] == sha and any(p["number"] == number and p["base"]["sha"] == base
                                                                  for p in r.get("pull_requests", []))]

    def jobs_for(run_id: int) -> list[dict]:
        return gh_all(f"repos/{repo}/actions/runs/{run_id}/jobs", "jobs")
    verdict, reason = decide(pr, files, total, blob, check_verdict(runs, jobs_for))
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
                body = {"merge_method": "squash", "sha": sha, "commit_title": f"List {pr['title'][:60]} (#{number})"}
                gh(f"repos/{repo}/pulls/{number}/merge", "-X", "PUT", "--input", "-", payload=body)
            elif verdict == "fail" and not dry:
                comments = gh_all(f"repos/{repo}/issues/{number}/comments")
                if not any(MARKER in c["body"] and c["user"]["login"] == me for c in comments):
                    gh(f"repos/{repo}/issues/{number}/comments", "-X", "POST", "--input", "-", payload={"body": FAIL_COMMENT})
        except (RuntimeError, KeyError, ValueError) as error:
            line = f"#{number}: error, {error}"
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
