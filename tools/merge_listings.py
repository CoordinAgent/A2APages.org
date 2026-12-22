#!/usr/bin/env python3
"""Merge listing pull requests that pass the automatic check; leave everything else for a person.

Run on a timer by the server (nothing here needs a model). For each open pull request on the repository it decides one of:
  merge  - the request adds exactly one file, agents/<name>.json, and the repository's "checks" run passed on its head;
  fail   - the same shape, but the check failed: one plain comment is left, the request stays open;
  wait   - the same shape, the check has not finished yet (a first-time contributor's check run is waiting for approval: it is approved here, because
           a request of this shape cannot change the check, which comes from the main branch);
  person - anything else (more files, other paths, a changed or removed listing, a draft): not touched, listed in the report.
It never merges anything it has not judged "merge", and it adds no limit on how many requests it handles.
Usage: merge_listings.py [--dry] [--repo OWNER/NAME] [--report FILE]   (needs the gh command signed in with write access)
"""
import argparse
import json
import re
import subprocess
import sys

REPO = "CoordinAgent/A2APages.org"
CHECK_NAME = "checks"
LISTING_PATH = re.compile(r"^agents/[A-Za-z0-9._-]+\.json$")
MARKER = "<!-- listing-check-failed -->"
FAIL_COMMENT = (MARKER + "\nThe automatic check did not pass for this listing, so it has not been merged. "
                "Open the failed check on this page to see the reason, fix the file, and push the change; the check runs again by itself.")


def gh(*args: str, payload: dict | None = None) -> dict | list | None:
    """One gh api call; returns the parsed JSON (or None for an empty answer). A failure raises with gh's own message."""
    cmd = ["gh", "api", *args]
    done = subprocess.run(cmd, input=json.dumps(payload) if payload is not None else None, capture_output=True, text=True, check=False)
    if done.returncode:
        raise RuntimeError(f"{' '.join(args)[:80]}: {(done.stderr or done.stdout).strip()[-200:]}")
    return json.loads(done.stdout) if done.stdout.strip() else None


def decide(pr: dict, files: list[dict], check: str | None) -> tuple[str, str]:
    """(verdict, reason) for one pull request; check is the 'checks' run's conclusion on its head, None while unfinished."""
    if pr.get("draft"):
        return "person", "the request is a draft"
    if len(files) != 1:
        return "person", f"it changes {len(files)} files, not exactly one listing file"
    one = files[0]
    if not LISTING_PATH.match(one["filename"]):
        return "person", f"it changes {one['filename']}, which is not a listing file"
    if one["status"] != "added":
        return "person", f"it {one['status']} an existing listing ({one['filename']})"
    if check == "success":
        return "merge", "the automatic check passed"
    if check in (None, "", "pending"):
        return "wait", "the automatic check has not finished"
    return "fail", f"the automatic check ended {check}"


def check_conclusion(runs: list[dict]) -> str | None:
    """Conclusion of the newest 'checks' run in a list of check runs; None while it is queued or running or absent."""
    mine = [r for r in runs if r["name"] == CHECK_NAME]
    if not mine:
        return None
    newest = max(mine, key=lambda r: r["started_at"] or "")
    return newest["conclusion"] if newest["status"] == "completed" else None


def approve_waiting_runs(repo: str, sha: str) -> int:
    """Approve the check runs that GitHub holds for a first-time contributor on this head. Only called for the one-listing-file shape."""
    held = (gh(f"repos/{repo}/actions/runs?head_sha={sha}&event=pull_request&per_page=20") or {}).get("workflow_runs", [])
    waiting = [r for r in held if r["conclusion"] == "action_required"]
    for item in waiting:
        gh(f"repos/{repo}/actions/runs/{item['id']}/approve", "-X", "POST")
    return len(waiting)


def run(repo: str, dry: bool) -> list[str]:
    """One pass over the open pull requests. Returns the lines of the report."""
    report = []
    for pr in gh(f"repos/{repo}/pulls?state=open&per_page=100") or []:
        number, sha = pr["number"], pr["head"]["sha"]
        files = gh(f"repos/{repo}/pulls/{number}/files?per_page=100") or []
        runs = (gh(f"repos/{repo}/commits/{sha}/check-runs?per_page=100") or {}).get("check_runs", [])
        verdict, reason = decide(pr, files, check_conclusion(runs))
        line = f"#{number} {pr['title'][:60]}: {verdict}, {reason}"
        if verdict == "merge" and not dry:
            title = f"List {pr['title'][:60]} (#{number})"
            body = {"merge_method": "squash", "sha": sha, "commit_title": title}
            gh(f"repos/{repo}/pulls/{number}/merge", "-X", "PUT", "--input", "-", payload=body)
        elif verdict == "wait" and not dry and approve_waiting_runs(repo, sha):
            line += " (check run approved)"
        elif verdict == "fail" and not dry:
            comments = gh(f"repos/{repo}/issues/{number}/comments?per_page=100") or []
            if not any(MARKER in c["body"] for c in comments):
                gh(f"repos/{repo}/issues/{number}/comments", "-X", "POST", "--input", "-", payload={"body": FAIL_COMMENT})
        report.append(line)
    return report


def main() -> int:
    """Parse the options, run one pass, print and optionally save the report."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry", action="store_true")
    parser.add_argument("--repo", default=REPO)
    parser.add_argument("--report", default="")
    args = parser.parse_args()
    report = run(args.repo, args.dry)
    people = [line for line in report if ": person," in line]
    print("\n".join(report) or "no open pull requests")
    if args.report:
        text = "\n".join(people) if people else "Nothing needs a person right now."
        with open(args.report, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
