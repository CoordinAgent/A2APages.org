#!/usr/bin/env python3
"""List the agents that people ask for with the form "Ask us to list an agent", and answer them.

Run on a timer by the server, after merge_listings.py (nothing here needs a model). For each open issue made with the form:
  list    - the card loads and passes this repository's own check_listing: one file is added in agents/, the person gets an answer,
            and the issue is closed;
  already - that card is listed: the person is told, and the issue is closed;
  fail    - the check found something: one comment says what, and the issue stays open. It is checked again on every pass, so a
            card that is fixed later is listed without anyone writing again;
  person  - the card's owner once asked to be removed: left for a person, and listed in the report.
An issue that was not made with the form is not touched. What people write is used as data only: the name and the address, never
the free text. A failure on one issue never stops the others. No limit on volume.
Usage: list_from_issues.py [--dry] [--repo OWNER/NAME] [--report FILE]   (run from a checkout of main; gh signed in with write access)
"""
import argparse
import base64
import fcntl
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_listing  # noqa: E402
from merge_listings import BRANCH, LOCK_PATH, REPO, gh, gh_all  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
NAME_HEAD, CARD_HEAD = "### Agent name", "### Address of its public agent card"
MARKER = "<!-- form-check-failed"
AUTHOR = {"name": "CoordinAgent", "email": "hello@coordinagent.org"}
LISTED_TEXT = ("Thank you. {name} is added, and it should show on https://a2apages.com within the hour. "
               "Your card loads and passes our check. "
               "We fetch it again every day, so changes you make to the card are picked up on their own.")
ALREADY_TEXT = ("Thank you. This card is already listed on https://a2apages.com. "
                "We fetch it again every day, so changes you make to the card are picked up on their own.")
FAIL_TEXT = ("Thank you. We could not list this one yet. What the automatic check found:\n\n```\n{detail}\n```\n"
             "When the card is fixed, you don't need to do anything else: we look again every few minutes. "
             "If the address is wrong, edit your request.")


def section(body: str, head: str) -> str:
    """What was written under one heading of the form."""
    lines = body.replace("\r\n", "\n").split("\n")
    if head not in lines:
        return ""
    rest = lines[lines.index(head) + 1:]
    end = next((at for at, line in enumerate(rest) if line.startswith("### ")), len(rest))
    return " ".join(" ".join(rest[:end]).split())


def asked(issue: dict) -> dict | None:
    """The listing that an issue asks for, or None when it was not made with the form."""
    body = issue.get("body") or ""
    if "pull_request" in issue or NAME_HEAD not in body or CARD_HEAD not in body:
        return None
    return {"name": section(body, NAME_HEAD), "card_url": section(body, CARD_HEAD).strip("<>`")}


def same(url: str) -> str:
    """An address in one form, so that capitals in the server name or a slash at the end don't make it look new."""
    parts = urlsplit(url)
    return f"{(parts.hostname or '').lower()}{parts.path.rstrip('/')}?{parts.query}"


def file_name(name: str, url: str, taken: set[str]) -> str:
    """A file name from the agent's name, with a few characters of its address when that name is taken."""
    short = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60].strip("-")
    short = short or re.sub(r"[^a-z0-9]+", "-", (urlsplit(url).hostname or "agent").lower()).strip("-")
    if f"{short}.json" in taken:
        short += "-" + hashlib.sha256(url.encode()).hexdigest()[:8]
    return f"{short}.json"


def check(listing: dict) -> str:
    """What is wrong with a listing, or nothing when it passes the same check as a pull request."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "listing.json"
        path.write_text(json.dumps(listing), encoding="utf-8")
        result = check_listing.check_file(path)
    if result.get("ok"):
        return ""
    card = result.get("card", {})
    missing = card.get("missing_fields")
    why = (result.get("problems") or ([f"the card has no {', '.join(missing)}"] if missing else None)
           or [card.get("problem") or "the agent card did not load as valid JSON with the required fields"])
    return "; ".join(str(item) for item in why)[:400]


def decide(listing: dict, listed: set[str], removed: set[str]) -> tuple[str, str]:
    """(verdict, reason) for one request."""
    if same(listing["card_url"]) in removed:
        return "person", "the owner of this card once asked to be removed"
    if same(listing["card_url"]) in listed:
        return "already", "the card is listed"
    wrong = check(listing)
    return ("fail", wrong) if wrong else ("list", "the automatic check passed")


def answer(repo: str, number: int, text: str) -> None:
    """Write one comment."""
    gh(f"repos/{repo}/issues/{number}/comments", "-X", "POST", "--input", "-", payload={"body": text})


def act(repo: str, number: int, listing: dict, verdict: str, reason: str, names: set[str], me: str) -> None:
    """Do what was decided: add the file, answer, close."""
    if verdict == "fail":
        mark = f"{MARKER} {hashlib.sha256((listing['card_url'] + reason).encode()).hexdigest()[:16]} -->"
        said = gh_all(f"repos/{repo}/issues/{number}/comments")
        if not any(mark in c["body"] and c["user"]["login"] == me for c in said):
            answer(repo, number, f"{mark}\n{FAIL_TEXT.format(detail=reason.replace(chr(96) * 3, chr(39)))}")
        return
    if verdict == "list":
        name = file_name(listing["name"], listing["card_url"], names)
        content = base64.b64encode((json.dumps(listing, ensure_ascii=False, indent=1) + "\n").encode()).decode()
        # Without a sha, GitHub refuses to write over a file that is already there.
        gh(f"repos/{repo}/contents/agents/{name}", "-X", "PUT", "--input", "-",
           payload={"message": f"List an agent asked for in #{number}", "content": content, "branch": BRANCH, "author": AUTHOR, "committer": AUTHOR})
        names.add(name)
        plain = re.sub(r"[`\n]", " ", listing["name"])
        answer(repo, number, LISTED_TEXT.format(name=f"`{plain}`"))
    if verdict == "already":
        answer(repo, number, ALREADY_TEXT)
    gh(f"repos/{repo}/issues/{number}", "-X", "PATCH", "--input", "-", payload={"state": "closed", "state_reason": "completed"})


def run(repo: str, dry: bool, root: Path = ROOT) -> list[str]:
    """One pass over the open issues. Returns the lines of the report."""
    files = list((root / "agents").glob("*.json"))
    names = {path.name for path in files}
    listed = {same(json.loads(path.read_text(encoding="utf-8")).get("card_url", "")) for path in files}
    removed = {same(line.strip()) for line in (root / "removed.txt").read_text(encoding="utf-8").splitlines() if line.startswith("https://")}
    me = (gh("user") or {}).get("login", "")
    report = []
    for issue in gh_all(f"repos/{repo}/issues?state=open&sort=created&direction=asc"):
        listing = asked(issue)
        if listing is None:
            continue
        number = issue["number"]
        try:
            verdict, reason = decide(listing, listed, removed)
            if not dry and verdict != "person":
                act(repo, number, listing, verdict, reason, names, me)
            if verdict == "list":
                listed.add(same(listing["card_url"]))
            report.append(f"#{number}: {verdict}, {reason}")
        except Exception as error:  # noqa: BLE001 - whatever one request does, the rest of the queue is still handled
            report.append(f"#{number}: error, {type(error).__name__}: {str(error)[:150]}")
    return report


def main() -> int:
    """Parse the options, wait for a pass over the pull requests to end, run one pass, print and optionally save the report."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry", action="store_true")
    parser.add_argument("--repo", default=REPO)
    parser.add_argument("--report", default="")
    args = parser.parse_args()
    lock = os.open(LOCK_PATH, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        report = run(args.repo, args.dry)
        if args.report:
            needs = [line for line in report if ": person," in line or ": error," in line]
            Path(args.report).write_text(("\n".join(needs) or "Nothing needs a person right now.") + "\n", encoding="utf-8")
    finally:
        os.close(lock)
    print("\n".join(report) or "no open requests from the form")
    return 0


if __name__ == "__main__":
    sys.exit(main())
