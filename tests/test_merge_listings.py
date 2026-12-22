"""Offline tests for tools/merge_listings.py: which pull requests it merges, comments on, or leaves to a person."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import merge_listings as m  # noqa: E402

PR = {"draft": False, "base": {"ref": "main"}}
ONE = [{"filename": "agents/foo-abc123.json", "status": "added", "sha": "b1"}]
BLOB = {"path": "agents/foo-abc123.json", "type": "blob", "mode": "100644", "size": 300, "sha": "b1"}


class DecideTests(unittest.TestCase):
    def test_one_new_listing_that_passed_merges(self):
        self.assertEqual(m.decide(PR, ONE, 1, BLOB, "success")[0], "merge")

    def test_failed_check_gets_a_comment_not_a_merge(self):
        self.assertEqual(m.decide(PR, ONE, 1, BLOB, "failure")[0], "fail")

    def test_anything_but_one_new_plain_listing_goes_to_a_person_even_when_the_check_passed(self):
        bad_names = ["README.md", ".github/workflows/checks.yml", "tools/check_listing.py", "agents/sub/foo.json", "agents/../x.json",
                     "agents/foo.json\n", "agents/foo.JSON"]
        for name in bad_names:
            self.assertEqual(m.decide(PR, [{"filename": name, "status": "added"}], 1, BLOB, "success")[0], "person", name)
        for status in ("modified", "removed", "renamed"):
            self.assertEqual(m.decide(PR, [{"filename": "agents/foo.json", "status": status}], 1, BLOB, "success")[0], "person", status)
        self.assertEqual(m.decide({**PR, "draft": True}, ONE, 1, BLOB, "success")[0], "person")
        self.assertEqual(m.decide({**PR, "base": {"ref": "other"}}, ONE, 1, BLOB, "success")[0], "person")
        self.assertEqual(m.decide(PR, ONE + ONE, 2, BLOB, "success")[0], "person")
        self.assertEqual(m.decide(PR, ONE, 101, BLOB, "success")[0], "person")
        self.assertEqual(m.decide(PR, [], 0, None, "success")[0], "person")

    def test_a_link_a_large_file_or_a_missing_sha_is_not_a_listing(self):
        for blob in ({**BLOB, "mode": "120000"}, {**BLOB, "mode": "100755"}, {**BLOB, "size": 10**6}, {**BLOB, "sha": "other"},
                     {**BLOB, "sha": ""}, {k: v for k, v in BLOB.items() if k != "size"}, None):
            self.assertEqual(m.decide(PR, ONE, 1, blob, "success")[0], "person", blob)
        no_sha = [{"filename": "agents/foo.json", "status": "added"}]
        self.assertEqual(m.decide(PR, no_sha, 1, {**BLOB, "sha": ""}, "success")[0], "person")


class PagingTests(unittest.TestCase):
    def test_every_page_is_read(self):
        original = m.gh
        m.gh = lambda path, payload=None: [{"n": i} for i in range(100)] if path.endswith("page=1") else [{"n": 100}]
        try:
            self.assertEqual(len(m.gh_all("repos/R/pulls?state=open")), 101)
        finally:
            m.gh = original


def fake_github(calls, files, comments=None, now=None):
    def fake(*args, payload=None):
        path = args[-1]
        calls.append((args, payload))
        if "&page=" in path:
            if not path.endswith("&page=1"):
                return []
            return [{"number": 1}] if "/pulls?" in path else (comments or [])
        if path == "user":
            return {"login": "bot"}
        if path.endswith("/pulls/1"):
            return now or {"number": 1, "title": "listing", "state": "open", "draft": False, "base": {"ref": "main"},
                           "head": {"sha": "abc"}, "mergeable": True}
        if path.endswith("/commits/main"):
            return {"sha": "basesha"}
        if "/compare/" in path:
            return {"status": "ahead", "files": files}
        if "/git/trees/" in path:
            return {"truncated": False, "tree": [BLOB]}
        return None
    return fake


class RunTests(unittest.TestCase):
    def run_with(self, fake, verdict=("success", ""), dry=False):
        original, original_check = m.gh, m.listing_check
        m.gh, m.listing_check = fake, lambda repo, sha: verdict
        try:
            return m.run("R", dry)
        finally:
            m.gh, m.listing_check = original, original_check

    def merges(self, calls):
        return [(a, p) for a, p in calls if any(x.endswith("/merge") for x in a)]

    def test_merge_is_pinned_to_the_judged_head_and_compares_against_the_exact_base(self):
        calls = []
        report = self.run_with(fake_github(calls, ONE))
        merges = self.merges(calls)
        self.assertEqual(len(merges), 1)
        self.assertEqual(merges[0][1]["sha"], "abc")
        self.assertTrue(any("/compare/basesha...abc" in a[-1] for a, _ in calls))
        self.assertIn("merge", report[0])

    def test_no_actions_runs_are_needed(self):
        calls = []
        self.run_with(fake_github(calls, ONE))
        self.assertFalse([a for a, _ in calls if any("/actions/" in x for x in a)])

    def test_a_listing_plus_a_workflow_change_is_never_merged(self):
        calls = []
        self.run_with(fake_github(calls, ONE + [{"filename": ".github/workflows/checks.yml", "status": "modified", "sha": "w"}]))
        self.assertFalse(self.merges(calls))

    def test_a_failure_is_commented_once_per_head_by_us_with_the_reason(self):
        calls = []
        self.run_with(fake_github(calls, ONE), ("failure", "card did not load"))
        posts = [p for a, p in calls if "POST" in a]
        self.assertEqual(len(posts), 1)
        self.assertIn("card did not load", posts[0]["body"])
        self.assertFalse(self.merges(calls))
        mark = f"{m.MARKER} abc -->"
        calls.clear()
        self.run_with(fake_github(calls, ONE, comments=[{"body": mark, "user": {"login": "bot"}}]), ("failure", "x"))
        self.assertFalse([a for a, _ in calls if "POST" in a])
        calls.clear()
        self.run_with(fake_github(calls, ONE, comments=[{"body": mark, "user": {"login": "stranger"}}]), ("failure", "x"))
        self.assertEqual(len([a for a, _ in calls if "POST" in a]), 1)

    def test_a_request_that_changed_before_the_merge_is_not_merged(self):
        calls = []
        base = fake_github(calls, ONE)
        reads = []

        def changing(*args, payload=None):
            if args[-1].endswith("/pulls/1"):
                reads.append(1)
                head = "abc" if len(reads) == 1 else "newer"
                return {"number": 1, "title": "t", "state": "open", "draft": False, "base": {"ref": "main"}, "head": {"sha": head}, "mergeable": True}
            return base(*args, payload=payload)
        self.run_with(changing)
        self.assertFalse(self.merges(calls))

    def test_main_moving_before_the_merge_stops_it(self):
        calls = []
        base = fake_github(calls, ONE)
        seen = []

        def moving(*args, payload=None):
            if args[-1].endswith("/commits/main"):
                seen.append(1)
                return {"sha": "basesha" if len(seen) == 1 else "newer"}
            return base(*args, payload=payload)
        report = self.run_with(moving)
        self.assertFalse(self.merges(calls))
        self.assertIn("wait", report[0])

    def test_an_incomplete_tree_is_left_to_a_person(self):
        calls = []
        base = fake_github(calls, ONE)

        def truncated(*args, payload=None):
            if "/git/trees/" in args[-1]:
                return {"truncated": True, "tree": [BLOB]}
            return base(*args, payload=payload)
        self.assertIn("person", self.run_with(truncated)[0])

    def test_dry_run_changes_nothing(self):
        calls = []
        self.run_with(fake_github(calls, ONE), dry=True)
        self.assertFalse([a for a, _ in calls if "-X" in a])

    def test_an_error_on_one_request_does_not_stop_the_pass(self):
        def fake(*args, payload=None):
            if args[-1].endswith("&page=1") and "/pulls?" in args[-1]:
                return [{"number": 1}, {"number": 2}]
            if args[-1] == "user":
                return {"login": "bot"}
            raise RuntimeError("boom")
        report = self.run_with(fake)
        self.assertEqual(len(report), 2)
        self.assertIn("error", report[1])


class ContainmentTests(unittest.TestCase):
    def test_a_surprising_exception_on_one_request_does_not_stop_the_queue(self):
        calls = []
        base = fake_github(calls, ONE)

        def two(*args, payload=None):
            if args[-1].endswith("&page=1") and "/pulls?" in args[-1]:
                return [{"number": 1}, {"number": 2}]
            if args[-1].endswith("/pulls/2"):
                raise TypeError("'NoneType' object is not iterable")
            return base(*args, payload=payload)
        original, original_check = m.gh, m.listing_check
        m.gh, m.listing_check = two, lambda repo, sha: ("success", "")
        try:
            report = m.run("R", True)
        finally:
            m.gh, m.listing_check = original, original_check
        self.assertEqual(len(report), 2)
        self.assertIn("merge", report[0])
        self.assertIn("error, TypeError", report[1])


class ListingCheckTests(unittest.TestCase):
    def test_a_good_file_passes_and_a_bad_card_fails_with_the_reason(self):
        import base64
        import json
        original_gh, original_check = m.gh, m.check_listing.check_file
        data = base64.b64encode(json.dumps({"name": "x", "card_url": "https://example.org/c.json"}).encode()).decode()
        m.gh = lambda path, payload=None: {"encoding": "base64", "content": data}
        try:
            m.check_listing.check_file = lambda path: {"ok": True}
            self.assertEqual(m.listing_check("R", "b1"), ("success", ""))
            m.check_listing.check_file = lambda path: {"ok": False, "problems": ["'name' is required and must be text"]}
            self.assertEqual(m.listing_check("R", "b1")[0], "failure")
            self.assertIn("'name' is required", m.listing_check("R", "b1")[1])
            m.gh = lambda path, payload=None: {"encoding": "none"}
            self.assertEqual(m.listing_check("R", "b1")[0], "failure")
        finally:
            m.gh, m.check_listing.check_file = original_gh, original_check


if __name__ == "__main__":
    unittest.main()
